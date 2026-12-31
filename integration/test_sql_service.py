import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, NamedTuple
lazy from collections.abc import Generator, Iterator
lazy from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from integration.test_read_only_role import (
    ATTEMPTS,
    CONTENT_HIDDEN_WITHOUT_AN_ERROR,
    NOT_STOPPED_BY_THE_DATABASE,
    purpose,
)
from sql_agent.query_check import VIEWS, CheckedQuery, check_query
from sql_agent.query_runner import Failure, Limits, QueryRunner, Result
from sql_agent.sql_service import create_app
lazy from integration.server import Server
lazy from integration.test_read_only_role import Attempt, Reading

RESTRICTED_NAMES = (
    "private",
    "employee",
    "salar",
    "contact",
    "account_manager",
    "euros_per_month",
)
READER_SESSIONS = "SELECT count(*) FROM pg_stat_activity WHERE usename = 'agent_reader'"
READER_PROCESSES = "SELECT pid FROM pg_stat_activity WHERE usename = 'agent_reader'"


LONGER = (
    "SELECT x || x || x || x || x || x || x || x || x || x AS x"
    " FROM (SHORTER OFFSET 0) AS shorter"
)
SLOW = "SELECT count(*) FROM LINES".replace(
    "LINES",
    ", ".join(f"order_lines AS lines{number}" for number in range(20)),
)
SORTS_MANY_ROWS = """
WITH many AS (
    SELECT a.order_id
    FROM order_lines AS a, order_lines AS b, order_lines AS c, order_lines AS d
)
SELECT a.order_id FROM many AS a, many AS b, many AS c, many AS d ORDER BY 1
"""


def text_of_12_characters(times_ten: int) -> str:
    sql = "SELECT name AS x FROM customers WHERE id = 1"
    for _ in range(times_ten):
        sql = LONGER.replace("SHORTER", sql)
    return sql


JOINED = [f"orders AS a{number} USING (id)" for number in range(150)]
OUT_OF_MEMORY = "SELECT 'marked in the query', x FROM (LARGE) AS large".replace(
    "LARGE",
    text_of_12_characters(times_ten=7),
)


class Failing(NamedTuple):
    purpose: str
    sql: str
    sqlstate: str
    message: str


FAILING = (
    Failing(
        "a customer's name read as a number",
        "SELECT name::int4 FROM customers",
        "22P02",
        "A text cannot be read as the type that the query needs.",
    ),
    Failing(
        "a column in two views",
        "SELECT id FROM orders JOIN customers ON customers.id = customer_id",
        "42702",
        "A column name can mean more than one column."
        " Put the view's name or alias before it. See character 8.",
    ),
    Failing(
        "more memory than a query may use",
        " JOIN ".join(["SELECT count(*) FROM orders", *JOINED]),
        "53200",
        "The query needs more memory than it may use.",
    ),
    Failing(
        "more temporary files than a query may use",
        SORTS_MANY_ROWS,
        "53400",
        "The query needs more temporary disk space than it may use.",
    ),
)


@pytest.fixture(autouse=True)
def database(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(server.port))
    monkeypatch.setenv("PGPASSWORD", server.reader_password)


@contextmanager
def service(limits: Limits | None = None) -> Generator[TestClient]:
    with TestClient(create_app(limits), "http://127.0.0.1:8000") as client:
        yield client


@pytest.fixture
def client() -> Iterator[TestClient]:
    with service() as client:
        yield client


def ask(client: TestClient, sql: str) -> dict[str, Any]:
    response = client.post("/queries", json={"sql": sql})
    assert response.status_code == 200
    return response.json()["answer"]


def wait_for_sessions(admin: psycopg.Connection, expected: int) -> None:
    deadline = time.monotonic() + 3
    while (found := admin.execute(READER_SESSIONS).fetchall()) != [(expected,)]:
        assert time.monotonic() < deadline, found
        time.sleep(0.05)
        admin.rollback()


def test_the_views_are_described_with_the_database_comments(client: TestClient) -> None:
    assert [view["name"] for view in client.get("/views").json()] == sorted(VIEWS)
    view = client.get("/views/exchange_rates").json()
    assert view["description"] == "One row for each currency and month, also for EUR"
    assert view["columns"][:2] == [
        {"name": "currency", "type": "text", "description": None},
        {"name": "month", "type": "date", "description": "The first day of the month"},
    ]
    for name, columns in VIEWS.items():
        described = client.get(f"/views/{name}").json()["columns"]
        assert tuple(column["name"] for column in described) == columns
    assert client.get("/views/salaries").status_code == 404


def test_a_result_is_exact_and_the_record_gives_it_again(client: TestClient) -> None:
    sql = (
        "SELECT name, 12345678901234567890.10 AS exact, segment"
        " FROM customers WHERE id >= 2 ORDER BY id"
    )
    record = client.post("/queries", json={"sql": sql}).json()
    assert record["sql"] == sql
    assert record["answer"] == {
        "outcome": "succeeded",
        "columns": [
            {"name": "name", "type": "text"},
            {"name": "exact", "type": "numeric"},
            {"name": "segment", "type": "text"},
        ],
        "rows": [
            ["Harbor Hotel", "12345678901234567890.10", "Hotel"],
            ["Quarry Kiosk", "12345678901234567890.10", None],
        ],
        "cut": False,
    }
    assert client.get(f"/queries/{record['id']}").json() == record


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("PGCLIENTENCODING", "LATIN1"),
        ("PGCLIENTENCODING", "SQL_ASCII"),
        ("PGDATESTYLE", "SQL, DMY"),
        ("PGTZ", "Asia/Tokyo"),
        ("PGOPTIONS", "-c DateStyle=German -c TimeZone=Asia/Tokyo"),
    ],
)
def test_the_environment_does_not_change_a_result(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)
    answer = ask(
        client,
        "SELECT 'Café' AS \"né\", DATE '01/02/2026' AS day,"
        " date_trunc('day', DATE '2026-01-02') AS start",
    )
    assert answer["columns"][0]["name"] == "né"
    assert answer["rows"] == [["Café", "2026-01-02", "2026-01-02 00:00:00+00"]]


def test_an_empty_result_has_its_columns(client: TestClient) -> None:
    answer = ask(client, "SELECT name FROM customers WHERE id = 0")
    assert answer["columns"] == [{"name": "name", "type": "text"}]
    assert (answer["rows"], answer["cut"]) == ([], False)


@pytest.mark.parametrize(
    "attempt",
    [*ATTEMPTS, *CONTENT_HIDDEN_WITHOUT_AN_ERROR, *NOT_STOPPED_BY_THE_DATABASE],
    ids=purpose,
)
def test_the_service_refuses_each_attempt_to_break_out(
    client: TestClient,
    attempt: Attempt | Reading,
) -> None:
    answer = ask(client, attempt.sql)
    assert answer["outcome"] == "rejected"
    assert not [name for name in RESTRICTED_NAMES if name in answer["message"]]


@pytest.mark.parametrize("case", FAILING, ids=lambda case: case.purpose)
def test_a_failed_query_gets_an_answer_of_our_own(
    client: TestClient,
    admin: psycopg.Connection,
    case: Failing,
) -> None:
    assert ask(client, case.sql) == {
        "outcome": "failed",
        "message": case.message,
        "sqlstate": case.sqlstate,
    }
    assert admin.execute("SELECT 1").fetchall() == [(1,)]


def test_a_slow_query_is_stopped_after_ten_seconds(
    client: TestClient,
    admin: psycopg.Connection,
) -> None:
    start = time.monotonic()
    answer = ask(client, SLOW)
    assert answer["outcome"] == "timed_out"
    assert 10 <= time.monotonic() - start < 11.5
    wait_for_sessions(admin, 0)


@pytest.mark.parametrize(
    ("limits", "sql", "rows"),
    [
        (Limits(rows=2), "SELECT id FROM customers ORDER BY id", [["1"], ["2"]]),
        (Limits(rows=3), "SELECT id FROM customers ORDER BY id", None),
        (Limits(bytes=10_000), text_of_12_characters(times_ten=3), []),
    ],
    ids=["rows", "exactly as many rows", "one wide row"],
)
def test_a_large_result_is_cut_and_marked(
    limits: Limits,
    sql: str,
    rows: list[list[str]] | None,
) -> None:
    with service(limits) as client:
        answer = ask(client, sql)
    assert answer["cut"] is (rows is not None)
    assert answer["rows"] == ([["1"], ["2"], ["3"]] if rows is None else rows)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM customers ORDER BY id",
        "SELECT id, name, 'å\"', NULL FROM customers ORDER BY id",
    ],
    ids=["one column", "four columns"],
)
def test_the_byte_limit_counts_the_rows_as_they_are_sent(sql: str) -> None:
    with service() as client:
        body = client.post("/queries", json={"sql": sql}).content
    sent = body.partition(b'"rows":')[2].rpartition(b',"cut":')[0]
    rows = json.loads(sent)
    with service(Limits(bytes=len(sent))) as client:
        fits = ask(client, sql)
    with service(Limits(bytes=len(sent) - 1)) as client:
        too_large = ask(client, sql)
    assert (fits["rows"], fits["cut"]) == (rows, False)
    assert (too_large["rows"], too_large["cut"]) == (rows[:-1], True)


def test_a_query_without_a_free_connection_is_told_so(
    admin: psycopg.Connection,
) -> None:
    limits = Limits(seconds=2, connections=1, seconds_in_line=0.2)
    with service(limits) as client, ThreadPoolExecutor() as threads:
        slow = threads.submit(ask, client, SLOW)
        wait_for_sessions(admin, 1)
        refused = client.post("/queries", json={"sql": "SELECT 1"})
        assert refused.status_code == 503
        assert refused.json() == {
            "detail": "Too many queries run at once. Try again.",
        }
        assert slow.result()["outcome"] == "timed_out"
        assert ask(client, "SELECT 1")["rows"] == [["1"]]


def test_a_query_that_postgresql_does_not_stop_keeps_its_place(
    server: Server,
    admin: psycopg.Connection,
) -> None:
    limits = Limits(seconds=1, connections=1, seconds_in_line=0.2)
    with service(limits) as client, ThreadPoolExecutor() as threads:
        slow = threads.submit(ask, client, SLOW)
        wait_for_sessions(admin, 1)
        ((process,),) = admin.execute(READER_PROCESSES).fetchall()
        server.signal("STOP", process)
        assert slow.result()["outcome"] == "timed_out"
        for _ in range(2):
            refused = client.post("/queries", json={"sql": "SELECT 1"})
            assert refused.status_code == 503
        wait_for_sessions(admin, 1)
        server.signal("CONT", process)
        wait_for_sessions(admin, 0)
        assert ask(client, "SELECT 1")["rows"] == [["1"]]


def test_a_marked_value_is_in_no_log(
    server: Server,
    admin: psycopg.Connection,
    log_folder: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    admin.execute("UPDATE private.customers SET name = 'marked in the data'")
    admin.commit()
    failing = (
        ("SELECT name::int4, 'marked in the query' FROM customers", "22P02"),
        ("SELECT 'marked in the query' + 1", "22P02"),
        ("SELECT 'marked in the query', id FROM customers GROUP BY name", "42803"),
        ("SELECT * FROM salaries WHERE 'marked in the query' <> ''", None),
        ("Which customers are marked in the question?", None),
    )
    with service() as client:
        for sql, sqlstate in failing:
            assert ask(client, sql)["sqlstate"] == sqlstate
    for sql in (OUT_OF_MEMORY, "SELECT marked_name"):
        answer = asyncio.run(QueryRunner(Limits()).run(CheckedQuery(sql)))
        assert isinstance(answer, Failure)

    with server.connect_as_reader() as reader:
        reader.execute("SELECT 'marked in the query'")
        process = reader.info.backend_pid
        seen = admin.execute(
            "SELECT query FROM pg_stat_activity WHERE pid = %s",
            [process],
        ).fetchall()
        assert seen == [("",)]
        admin.execute("SELECT pg_terminate_backend(%s)", [process])
        with pytest.raises(psycopg.OperationalError):
            reader.execute("SELECT 1")
    with pytest.raises(psycopg.DataError):
        admin.execute("SELECT 'a value of the administrator'::int4")

    log = server.log()
    assert "a value of the administrator" in log
    assert "CachedPlan" in log
    assert "terminating connection due to administrator command" in log
    usage = (log_folder / "queries.jsonl").read_text()
    assert "SELECT name::int4, ? FROM customers" in usage
    for text in (log, usage, caplog.text):
        assert "marked" not in text


def test_the_service_goes_on_after_the_database_ends_a_connection(
    client: TestClient,
    admin: psycopg.Connection,
) -> None:
    with ThreadPoolExecutor() as threads:
        slow = threads.submit(ask, client, SLOW)
        wait_for_sessions(admin, 1)
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE usename = 'agent_reader'",
        )
        assert slow.result()["message"] == "The database stopped the query."
    assert ask(client, "SELECT 1")["rows"] == [["1"]]


def test_an_abandoned_query_stops_and_frees_its_connection(
    admin: psycopg.Connection,
) -> None:
    async def abandon() -> object:
        runner = QueryRunner(Limits(connections=1))
        query = asyncio.create_task(runner.run(check_query(SLOW)))
        await asyncio.to_thread(wait_for_sessions, admin, 1)
        query.cancel()
        await asyncio.wait({query})
        await asyncio.to_thread(wait_for_sessions, admin, 0)
        return await runner.run(check_query("SELECT 1"))

    answer = asyncio.run(abandon())
    assert isinstance(answer, Result)


def test_a_query_that_passed_the_check_by_mistake_changes_nothing() -> None:
    async def run(*queries: str) -> list[object]:
        runner = QueryRunner(Limits())
        return [
            (await runner.run(CheckedQuery(sql))).model_dump(include={"rows"})["rows"]
            for sql in queries
        ]

    before, _, after, read_only = asyncio.run(
        run(
            "SELECT current_setting('statement_timeout')",
            "SELECT set_config('statement_timeout', '0', false)",
            "SELECT current_setting('statement_timeout')",
            "SELECT current_setting('transaction_read_only')",
        ),
    )
    assert before == after == (("12s",),)
    assert read_only == (("on",),)
    refused = asyncio.run(
        QueryRunner(Limits()).run(
            CheckedQuery("SELECT 1; COMMIT; ALTER ROLE agent_reader PASSWORD NULL"),
        ),
    )
    assert refused.outcome == "failed"


def test_an_unreachable_database_shows_no_password(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("PGPASSWORD", "marked-password")
    with service() as client:
        response = client.post("/queries", json={"sql": "SELECT 1"})
        assert client.get("/healthz").status_code == 200
    assert response.status_code == 503
    assert response.json() == {"detail": "The database cannot be reached."}
    assert "password authentication failed" in caplog.text
    assert "marked-password" not in caplog.text
