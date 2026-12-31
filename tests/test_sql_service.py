import json
import socket
import stat
import sys
lazy from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sql_agent.query_check import MAX_CHARACTERS
from sql_agent.sql_service import app, create_app
from sql_agent.usage_log import QueryLine, UsageLog
from sql_agent.users import (
    USER_HEADER,
    USERS_PER_HOUR,
    QueryCount,
    TooManyQueriesError,
)
from tests.full_disk import full_disk

SERVICE = "http://127.0.0.1:8000"


def test_health_check_answers_ok() -> None:
    response = TestClient(app, SERVICE).get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_a_rejected_query_is_recorded_without_a_database() -> None:
    client = TestClient(app, SERVICE)

    record = client.post("/queries", json={"sql": "DELETE FROM customers"}).json()

    assert record["sql"] == "DELETE FROM customers"
    assert record["answer"] == {
        "outcome": "rejected",
        "message": "Only SELECT is allowed, also inside WITH.",
        "sqlstate": None,
    }
    assert client.get(f"/queries/{record['id']}").json() == record


@pytest.mark.parametrize(
    "body",
    [
        "",
        '"SELECT 1"',
        '{"sql": 1}',
        '{"sql": "\\ud800"}',
        '{"sql": "SELECT \'kött\'"}'.encode("latin-1"),
        json.dumps({"sql": "x" * (MAX_CHARACTERS + 1)}),
    ],
    ids=["empty", "no object", "a number", "half a character", "not UTF-8", "too long"],
)
def test_a_body_without_a_usable_query_is_refused(body: str | bytes) -> None:
    headers = {"Content-Type": "application/json"}

    response = TestClient(app, SERVICE).post("/queries", content=body, headers=headers)

    assert response.status_code == 422
    assert "SQL" in response.json()["detail"]


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost:8000", 200),
        ("[::1]:8000", 200),
        ("service:8000", 200),
        ("service", 200),
        ("evil.example", 403),
        ("127.0.0.1.evil.example:8000", 403),
        ("[::1].evil.example", 403),
        ("evil.example:8000@127.0.0.1", 403),
        ("", 403),
    ],
)
def test_a_name_that_is_not_its_own_gets_no_answer(host: str, status: int) -> None:
    client = TestClient(app, SERVICE)
    headers = {"Host": host}

    query = client.post("/queries", json={"sql": "DELETE"}, headers=headers)

    assert query.status_code == status
    assert client.get("/healthz", headers=headers).status_code == status


@pytest.mark.parametrize("host", ["a..b", "a" * 70, "\udcff"])
def test_a_host_name_that_cannot_exist_says_that_the_database_is_not_reached(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
) -> None:
    def look_up(name: str, *_given: object, **_options: object) -> None:
        name.encode("idna")

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setenv("PGHOST", host)
    client = TestClient(app, SERVICE)

    answer = client.post("/queries", json={"sql": "SELECT 1"})

    assert answer.status_code == 503
    assert answer.json() == {"detail": "The database cannot be reached."}


def test_an_unknown_record_is_not_found() -> None:
    assert TestClient(app, SERVICE).get("/queries/unknown").status_code == 404


def send(client: TestClient, sql: str, user: str) -> int:
    headers = {USER_HEADER: user}
    return client.post("/queries", json={"sql": sql}, headers=headers).status_code


def logged(folder: Path) -> list[QueryLine]:
    lines = (folder / "queries.jsonl").read_text().splitlines()
    return [QueryLine.model_validate_json(line) for line in lines]


def test_made_up_names_have_a_limit_and_take_nothing_from_a_user() -> None:
    count = QueryCount(per_hour=2)
    count.add("anna")
    for number in range(USERS_PER_HOUR - 1):
        count.add(f"made-up-{number}")

    with pytest.raises(TooManyQueriesError, match="1,000 users"):
        count.add("one-more")
    count.add("anna")
    with pytest.raises(TooManyQueriesError, match="This user has sent 2 queries"):
        count.add("anna")


def test_one_user_at_the_limit_does_not_stop_another() -> None:
    client = TestClient(create_app(queries_per_hour=2), SERVICE)
    sent = [send(client, "DELETE", user) for user in ("anna", "bo", "anna", "anna")]

    refused = client.post(
        "/queries",
        json={"sql": "SELECT 1"},
        headers={USER_HEADER: "anna"},
    )

    assert sent == [200, 200, 200, 429]
    assert refused.json() == {
        "detail": "This user has sent 2 queries in the last hour, and one user cannot"
        " send more. Try again later.",
    }
    assert send(client, "DELETE", "bo") == 200


@pytest.mark.parametrize("name", ["", "Anna", "a@example.com", "-a", "a" * 33, "a\tb"])
def test_a_name_in_another_form_is_refused(name: str) -> None:
    assert send(TestClient(app, SERVICE), "SELECT 1", name) == 422


SAVED = {
    """SELECT nam FROM customers AS c -- marked
WHERE name <> E'marked' AND note LIKE '%marked%' AND id = 4711.5""": (
        "SELECT name1 FROM customers AS name2"
        " WHERE name <> ? AND note LIKE ? AND id = ?"
    ),
    """SELECT nam AS "marked å", 'å' /* marked */ FROM marked."marked å\"""": (
        "SELECT name1 AS name2, ? FROM name3.name2"
    ),
    "SELECT nam AS year, true AS local FROM customers ORDER BY year": (
        "SELECT name1 AS name2, ? AS name3 FROM customers ORDER BY name2"
    ),
    "DELETE FROM salaries WHERE id = 4711": "DELETE FROM name1 WHERE id = ?",
    "Which customers are marked?": None,
    "SELECT 'marked": None,
    "SELECT 1; SELECT 'marked'": None,
}


@pytest.mark.parametrize(("sql", "saved"), SAVED.items())
def test_the_log_has_the_query_without_its_values(
    log_folder: Path,
    sql: str,
    saved: str | None,
) -> None:
    client = TestClient(app, SERVICE)

    assert send(client, sql, "anna") == 200

    (line,) = logged(log_folder)
    assert (line.user, line.query, line.outcome) == ("anna", saved, "rejected")
    kept = json.loads((log_folder / "queries.jsonl").read_text())
    del kept["time"], kept["milliseconds"]
    assert "marked" not in str(kept)
    assert "4711" not in str(kept)


def test_a_full_log_keeps_one_earlier_file(log_folder: Path) -> None:
    client = TestClient(app, SERVICE)
    send(client, "SELECT 1; SELECT 2", "first")
    (line,) = logged(log_folder)
    size = (log_folder / "queries.jsonl").stat().st_size
    log = UsageLog("queries", max_bytes=2 * size)

    for user in ("other", "third", "forth", "fifth"):
        log.write(line.model_copy(update={"user": user}))

    assert [line.user for line in logged(log_folder)] == ["fifth"]
    earlier = (log_folder / "queries.old.jsonl").read_text()
    assert "third" in earlier
    assert "forth" in earlier


def test_half_a_line_that_did_not_fit_is_taken_out_of_the_log(
    log_folder: Path,
) -> None:
    client = TestClient(app, SERVICE)
    send(client, "SELECT 1; SELECT 2", "first")

    with full_disk() as leave_room:
        leave_room(log_folder / "queries.jsonl", 20)
        send(client, "SELECT 1; SELECT 2", "second")
    send(client, "SELECT 1; SELECT 2", "third")

    assert [line.user for line in logged(log_folder)] == ["first", "third"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such rights")
def test_only_the_owner_can_read_the_log(log_folder: Path) -> None:
    send(TestClient(app, SERVICE), "SELECT 1; SELECT 2", "anna")

    log = log_folder / "queries.jsonl"
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert stat.S_IMODE(log_folder.stat().st_mode) == 0o700


def test_a_log_that_cannot_be_written_does_not_stop_the_query(
    log_folder: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    log_folder.write_text("a file in the way")

    assert send(TestClient(app, SERVICE), "SELECT 1; SELECT 2", "anna") == 200
    assert "the usage log cannot be written" in caplog.text
