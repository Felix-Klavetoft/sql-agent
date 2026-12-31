import asyncio
import json
import sys
import time
from dataclasses import replace
from functools import partial
from typing import Any, NamedTuple
lazy from collections.abc import Iterator
lazy from pathlib import Path

import httpx2
import pytest

from sql_agent.agent import MAX_REPLIES, Asked, Model, Stopped, ask
from sql_agent.agent_program import (
    DEFAULT_MODEL,
    MAX_OUTPUT_TOKENS,
    UnwantedToolsError,
    limited_options,
    program_folder,
    run_program,
)
from sql_agent.command import cost
from sql_agent.handover import Answer, Filled, NoAnswer, QuestionBack
from sql_agent.places import Cell
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column, Failure, Result, View, ViewColumn
from sql_agent.question_tools import (
    MAX_FAILED_QUERIES,
    MAX_QUERIES,
    SHOWN_CHARACTERS,
    WORD_LIST,
    QuestionTools,
    result_text,
)
from sql_agent.sample_data import BUSINESS_DATE, FIRST_DAY
from sql_agent.service_client import NoServiceError, SqlService
from sql_agent.spending import Ledger, NoRoomError
from sql_agent.sql_service import create_app
from trials.agent_tools import FAKE_KEY, fake_model_access
from trials.fake_model_api import (
    FakeModelApi,
    Reply,
    ToolCall,
    serve_fake_model,
    stream_events,
)
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_check import CheckedQuery
lazy from sql_agent.query_runner import Limits

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the agent runs on macOS and Linux",
)

COUNT = "SELECT count(*) FROM customers"
LIST = Reply([ToolCall("mcp__sql__list_tables", {})])
DESCRIBE = Reply([ToolCall("mcp__sql__describe_table", {"table": "customers"})])
GOOD_QUERY = Reply([ToolCall("mcp__sql__run_query", {"sql": COUNT})])
BAD_QUERY = Reply([ToolCall("mcp__sql__run_query", {"sql": "DELETE FROM customers"})])
ANSWER = Answer(
    answer="There are {1.1.count customers}.",
    assumptions=("All of them count.",),
)
SHOWN = Filled(
    Answer(
        answer="There are 60 customers [1].",
        assumptions=("All of them count.",),
    ),
    ("Query 1, row 1, count",),
    cells=(Cell(1, 1, "count"),),
    marked=((Cell(1, 1, "count"),),),
)
NO_ANSWER = NoAnswer(reason="The queries ran out.")
YEARS = "SELECT extract(year FROM id) AS year, count(*) FROM customers GROUP BY 1"
YEARS_QUERY = Reply([ToolCall("mcp__sql__run_query", {"sql": YEARS})])
BY_YEAR = Result(
    columns=(Column(name="year", type="numeric"), Column(name="count", type="int8")),
    rows=(("2025", "31"), ("2026", "29")),
    cut=False,
)


class DatabaseStandIn:
    def __init__(self, _limits: Limits) -> None:
        self.columns = (ViewColumn(name="id", type="int4", description="A number"),)

    async def views(self) -> tuple[View, ...]:
        return (View(name="customers", description="Buyers", columns=self.columns),)

    async def run(self, query: CheckedQuery) -> Result | Failure:
        if "year" in query:
            return BY_YEAR
        count = Column(name="count", type="int8")
        return Result(columns=(count,), rows=(("60",),), cut=False)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> SqlService:
    monkeypatch.setattr("sql_agent.sql_service.QueryRunner", DatabaseStandIn)
    transport = httpx2.ASGITransport(app=create_app())
    return SqlService(httpx2.AsyncClient(transport=transport, base_url="http://service"))


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    path = tmp_path / "spending.jsonl"
    path.touch()
    return Ledger(path, "question", limit_usd=5)


def say(handover: Handover) -> Reply:
    return Reply(text=handover.model_dump_json())


class Fake(NamedTuple):
    service: SqlService
    ledger: Ledger

    def ask(
        self,
        *replies: Reply,
        seconds: float = 30,
    ) -> tuple[Asked, FakeModelApi]:
        with serve_fake_model(list(replies)) as api:
            model = Model(DEFAULT_MODEL, fake_model_access(api))
            asked = ask("How many?", self.service, self.ledger, model, seconds)
            return asyncio.run(asked), api


@pytest.fixture
def fake(service: SqlService, ledger: Ledger) -> Fake:
    return Fake(service, ledger)


def test_the_agent_answers_from_the_schema_the_word_list_and_a_query(
    fake: Fake,
) -> None:
    asked, api = fake.ask(LIST, DESCRIBE, GOOD_QUERY, say(ANSWER))

    assert asked.outcome == SHOWN
    [record] = asked.attempts
    assert isinstance(record, QueryRecord)
    assert record.sql == COUNT
    seen = json.loads(api.model_requests[-1].body)["messages"]
    results = json.dumps(seen, ensure_ascii=False)
    assert "- customers: Buyers" in results
    assert "- id int4: A number" in results
    assert json.dumps(WORD_LIST, ensure_ascii=False).strip('"') in results
    assert json.dumps('1 ["60"]').strip('"') in results
    assert fake.ledger.spent() == {"question": asked.usd}


def test_the_program_gets_the_key_and_nothing_else_from_the_terminal(
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "a token from the terminal")

    _, api = fake.ask(say(QuestionBack(question="Which year?")))

    assert [request.credentials for request in api.model_requests] == [{FAKE_KEY}]
    assert json.loads(api.model_requests[0].body)["max_tokens"] == MAX_OUTPUT_TOKENS
    assert api.other_requests == []


@pytest.mark.parametrize(
    ("replies", "attempts"),
    [
        ([GOOD_QUERY] * (MAX_QUERIES + 1), MAX_QUERIES),
        ([GOOD_QUERY, *[BAD_QUERY] * (MAX_FAILED_QUERIES + 1)], 1 + MAX_FAILED_QUERIES),
    ],
    ids=["queries", "failed queries"],
)
def test_past_the_limit_no_query_runs_and_no_answer_is_accepted(
    fake: Fake,
    replies: list[Reply],
    attempts: int,
) -> None:
    asked, _ = fake.ask(*replies, say(ANSWER), say(NO_ANSWER))

    assert asked.outcome == Filled(NO_ANSWER)
    assert len(asked.attempts) == attempts


@pytest.mark.parametrize(
    "first",
    [Reply(text="There are 60."), Reply(text='{"outcome": "answer"}'), say(ANSWER)],
    ids=["no JSON", "no assumptions", "no query that gave a result"],
)
def test_an_answer_in_the_wrong_form_is_sent_back(fake: Fake, first: Reply) -> None:
    asked, _ = fake.ask(first, say(NO_ANSWER))

    assert asked.outcome == Filled(NO_ANSWER)


def test_the_agent_corrects_a_number_that_points_nowhere(fake: Fake) -> None:
    wrong = Answer(answer="There are 61, or {1.2.count customers}.", assumptions=())

    asked, api = fake.ask(GOOD_QUERY, say(wrong), say(ANSWER))

    assert asked.outcome == SHOWN
    seen = api.model_requests[-1].body
    assert "No result has been named for 61." in seen
    assert "{1.2.count customers}: you got 1 rows from query 1, not a row 2." in seen


def test_an_answer_whose_number_points_nowhere_is_not_shown(fake: Fake) -> None:
    wrong = say(Answer(answer="There are 61.", assumptions=()))

    asked, _ = fake.ask(GOOD_QUERY, wrong, wrong, wrong)

    assert isinstance(asked.outcome, Stopped)
    assert "61" not in asked.outcome.reason


def of_year(year: int, row: int, *, more: str = "", assumed: bool = False) -> Reply:
    text = f"In {year} there were {{1.{row}.count customers}}{more}."
    assumptions = (text,) if assumed else ()
    return say(Answer(answer="Yes." if assumed else text, assumptions=assumptions))


RIGHT = of_year(2026, 2)
DOUBTFUL = of_year(2026, 1)
ALSO_DOUBTFUL = of_year(2025, 2)
A_PROBLEM = of_year(2026, 2, more=", or 29")
BOTH = of_year(2026, 1, more=", or 31")
COSTLY = replace(LIST, output_tokens=MAX_OUTPUT_TOKENS)
IS_2025 = "it is from the row of year 2025, and the text before it says 2026"
IS_2026 = "it is from the row of year 2026, and the text before it says 2025"


@pytest.mark.parametrize(
    ("replies", "requests", "reasons"),
    [
        ([DOUBTFUL, DOUBTFUL], 2, [IS_2025]),
        ([DOUBTFUL, RIGHT], 2, []),
        ([DOUBTFUL, ALSO_DOUBTFUL], 2, [IS_2026]),
        ([BOTH, DOUBTFUL], 2, [IS_2025]),
        ([A_PROBLEM, A_PROBLEM, DOUBTFUL, DOUBTFUL], 4, [IS_2025]),
        ([DOUBTFUL, A_PROBLEM, A_PROBLEM, A_PROBLEM], 4, [IS_2025]),
        ([DOUBTFUL, A_PROBLEM, A_PROBLEM, RIGHT], 4, []),
        ([DOUBTFUL, *[COSTLY] * 9], 5, [IS_2025]),
        ([of_year(2026, 1, assumed=True)] * 2, 2, [IS_2025]),
    ],
    ids=[
        "handed over unchanged",
        "corrected",
        "two doubts in a row",
        "a problem and a doubt",
        "after two corrections",
        "a text that cannot be shown after it",
        "both corrections after it",
        "a limit that stops the agent after it",
        "in an assumption",
    ],
)
def test_a_doubt_is_sent_back_once_and_never_takes_away_the_answer(
    fake: Fake,
    replies: list[Reply],
    requests: int,
    reasons: list[str],
) -> None:
    asked, api = fake.ask(YEARS_QUERY, *replies)

    assert isinstance(asked.outcome, Filled)
    assert [doubt.reason for doubt in asked.outcome.doubts] == reasons
    assert len(api.model_requests) == 1 + requests


def test_the_agent_gets_a_problem_and_a_doubt_in_one_message(fake: Fake) -> None:
    _, api = fake.ask(YEARS_QUERY, BOTH, RIGHT)

    seen = api.model_requests[-1].body
    assert "No result has been named for 31." in seen
    assert f"{{1.1.count customers}}: {IS_2025}." in seen


def test_the_question_stops_when_the_form_stays_wrong(fake: Fake) -> None:
    asked, api = fake.ask(Reply(text="60"))

    assert isinstance(asked.outcome, Stopped)
    assert len(api.model_requests) == 3
    assert fake.ledger.spent() == {"question": asked.usd}


@pytest.mark.parametrize(
    ("reply", "requests", "reason"),
    [
        (LIST, MAX_REPLIES, "replies"),
        (replace(LIST, output_tokens=8000), 4, "$0.50"),
    ],
    ids=["replies", "dollars"],
)
def test_a_cap_stops_the_question(
    fake: Fake,
    reply: Reply,
    requests: int,
    reason: str,
) -> None:
    asked, api = fake.ask(*[reply] * (MAX_REPLIES + 1))

    assert isinstance(asked.outcome, Stopped)
    assert reason in asked.outcome.reason
    assert len(api.model_requests) == requests


def test_the_time_limit_leaves_the_whole_reservation_as_spent(fake: Fake) -> None:
    asked, _ = fake.ask(Reply(wait=partial(time.sleep, 30)), seconds=1)

    assert asked == Asked(Stopped("The agent ran out of time."), [], None)
    assert fake.ledger.spent() == {"question": 1.0}


@pytest.mark.parametrize(
    "counts",
    [(None,), (None, 150), (5, 150)],
    ids=["no usage", "usage only in a later event", "usage in two events"],
)
def test_a_reply_without_its_final_usage_leaves_the_cost_unknown(
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
    counts: tuple[int | None, ...],
) -> None:
    def reported(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
        *first, final, stop = stream_events(message)
        del final["usage"]
        yield from first
        for count in counts:
            yield final | ({"usage": {"output_tokens": count}} if count else {})
        yield stop

    monkeypatch.setattr("trials.fake_model_api.stream_events", reported)
    question = QuestionBack(question="Which year?")

    asked, _ = fake.ask(say(question))

    assert (asked.outcome, asked.usd) == (Filled(question), None)
    assert "The cost is not known, so $1.00 is counted." in cost(asked, fake.ledger)
    assert fake.ledger.spent() == {"question": 1.0}


@pytest.mark.parametrize(
    ("program", "reasons"),
    [
        (None, ["The SDK cannot find it."]),
        ("", ["Failed to start Claude Code: [Errno 13] Permission denied"]),
        (
            "#!/bin/sh\nexit 3\n",
            [
                "Command failed with exit code 3",
                "Cannot write to terminated process (exit code: 3)",
            ],
        ),
    ],
    ids=["missing", "not a program", "ends at once"],
)
def test_a_program_that_cannot_start_gives_the_reason_and_costs_nothing(
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    program: str | None,
    reasons: list[str],
) -> None:
    path = tmp_path / "program"
    if program is not None:
        path.write_text(program)
        path.chmod(0o755 if program else 0o644)

    monkeypatch.setattr("sql_agent.agent_program.BUNDLED_PROGRAM", path)

    asked, api = fake.ask(say(ANSWER))

    assert isinstance(asked.outcome, Stopped)
    starts = tuple(f"The agent's program cannot start. {one}" for one in reasons)
    assert asked.outcome.reason.startswith(starts)
    assert "\n" not in asked.outcome.reason
    assert api.model_requests == []
    assert fake.ledger.spent() == {"question": 0}


def test_a_question_without_room_never_reaches_the_model(fake: Fake) -> None:
    fake.ledger.reserve("earlier", 4.5)

    with serve_fake_model([]) as api:
        model = Model(DEFAULT_MODEL, fake_model_access(api))
        with pytest.raises(NoRoomError):
            asyncio.run(ask("How many?", fake.service, fake.ledger, model))

    assert api.model_requests == []
    assert fake.ledger.spent() == {"question": 4.5}


def test_the_run_stops_when_the_program_has_another_tool() -> None:
    with serve_fake_model([]) as api, program_folder() as root:
        options = replace(
            limited_options(root, []),
            tools=["Read"],
            env=fake_model_access(api),
        )
        with pytest.raises(UnwantedToolsError, match="Read"):
            asyncio.run(run_program("Hello", options, root, seconds=30))


def test_a_query_that_the_service_did_not_run_counts_as_failed() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(message="refused", request=request)

    http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(refuse),
        base_url="http://service",
    )
    tools = QuestionTools(SqlService(http))

    result = asyncio.run(tools.answer_query(COUNT))

    assert result["is_error"]
    assert "cannot be reached" in result["content"][0]["text"]
    assert tools.queries_left() == MAX_QUERIES - 1
    asyncio.run(tools.answer_query(COUNT))
    asyncio.run(tools.answer_query(COUNT))
    assert tools.queries_left() == 0


NOT_CODED = httpx2.ByteStream(b"plain text")


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "zstd"])
def test_an_answer_that_cannot_be_decoded_is_not_from_the_service(
    encoding: str,
) -> None:
    def garble(_: httpx2.Request) -> httpx2.Response:
        coded = {"content-encoding": encoding}
        return httpx2.Response(200, headers=coded, stream=NOT_CODED)

    http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(garble),
        base_url="http://service",
    )

    with pytest.raises(NoServiceError, match="not one that the SQL service gives"):
        asyncio.run(SqlService(http).views())


def names(rows: int, *, cut: bool = False) -> Result:
    column = Column(name="name", type="text")
    return Result(columns=(column,), rows=(("Line\nbreak",),) * rows, cut=cut)


@pytest.mark.parametrize(
    ("result", "shown", "note"),
    [
        (names(50), 50, "The whole result"),
        (names(51), 50, "Cut after 50 rows"),
        (names(3, cut=True), 3, "Cut after 3 rows"),
    ],
    ids=["whole", "too many rows", "cut by the service"],
)
def test_the_agent_is_told_when_a_result_is_cut(
    result: Result,
    shown: int,
    note: str,
) -> None:
    header, *lines, last = result_text(result).splitlines()

    assert header == '["name text"]'
    assert lines == [f'{n} ["Line\\nbreak"]' for n in range(1, shown + 1)]
    assert last.startswith(note)


def test_a_wide_result_stays_within_the_characters_of_a_tool_result() -> None:
    column = Column(name="x" * 63, type="text")
    result = Result(columns=(column,) * 100, rows=(("y" * 99,) * 100,), cut=False)

    text = result_text(result)

    assert len(text) <= SHOWN_CHARACTERS
    assert text.splitlines()[-1].startswith("Cut after 0 rows")


def test_the_word_list_has_the_dates_of_the_sample_data() -> None:
    assert f"business date, {BUSINESS_DATE}." in WORD_LIST
    assert f"first possible order date is {FIRST_DAY}" in WORD_LIST
