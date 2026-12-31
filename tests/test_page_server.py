import argparse
import asyncio
import gc
import logging
import re
import socket
import sys
import time
import tracemalloc
from dataclasses import replace
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from time import monotonic
from unittest.mock import Mock
lazy from collections.abc import Iterator, Sequence

import httpx2
import pytest
from fastapi.testclient import TestClient

from sql_agent.agent import Asked, Stopped
from sql_agent.agent_program import DEFAULT_MODEL
from sql_agent.command import ADDRESS_VARIABLE, KEY_VARIABLE, NotAskedError
from sql_agent.handover import (
    Answer,
    Filled,
    NoAnswer,
    QuestionBack,
    read_handover,
)
from sql_agent.page import Typed
from sql_agent.page_server import (
    KEPT_QUESTIONS,
    KEPT_SECONDS,
    Reply,
    live_app,
    main,
    saved_app,
)
from sql_agent.page_server import asker as asker_for
from sql_agent.places import Cell, Doubt
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column, Failure, Result
from sql_agent.question_tools import QuestionTools
from sql_agent.saved_answers import SavedAnswer, read_answers
from sql_agent.service_client import ServiceError, SqlService, http_client
from sql_agent.spending import DailyLimit, Ledger
from sql_agent.sql_service import create_app
from sql_agent.users import QUESTIONS_PER_DAY, USD_PER_DAY
from tests.test_agent import ANSWER, GOOD_QUERY, DatabaseStandIn, say
from trials.agent_tools import FAKE_KEY
from trials.fake_model_api import serve_fake_model
lazy from sql_agent.handover import Handover
lazy from sql_agent.question_tools import Attempt

PAGE = "http://127.0.0.1:8080"
SAVED = Path(__file__).parents[1] / "saved" / "answers.jsonl"
TOTALS = ["cell-1-1-2", "cell-1-2-2", "cell-1-3-2"]
OWN = {"Origin": PAGE}
FORM = {"question": "How many customers?", "user": "anna"}
NOW = datetime(2026, 12, 28, 9, 30, tzinfo=UTC)
HOSTILE = "\"'><script>alert(1)</script><a href=x onclick=y>"
LONG_NUMBER = "9" * 5_000
SIXTY = Result(columns=(Column(name="n", type="int8"),), rows=(("60",),), cut=False)


def record(answer: Result | Failure, sql: str = "SELECT 1") -> QueryRecord:
    return QueryRecord(sql=sql, started_at=NOW, milliseconds=1, answer=answer)


def saved_page(
    outcome: Filled | Stopped,
    attempts: Sequence[Attempt] = (),
    *,
    question: str = "How many customers?",
    model: str | None = "claude-opus-5-6",
) -> str:
    asked = Asked(outcome, list(attempts), 0.25)
    saved = SavedAnswer.of(asked, question, NOW, model)
    response = TestClient(saved_app([saved]), PAGE).get("/")
    assert response.status_code == 200
    return response.text


class Asker:
    def __init__(self) -> None:
        self.typed: list[Typed] = []
        self.may_answer = asyncio.Event()
        self.may_answer.set()
        self.error: Exception | None = None
        self.was_stopped = False

    async def __call__(self, typed: Typed) -> Reply:
        self.typed.append(typed)
        try:
            await self.may_answer.wait()
        except asyncio.CancelledError:
            self.was_stopped = True
            raise
        if self.error:
            raise self.error
        filled = Filled(Answer(answer="There are 60.", assumptions=()))
        return Reply(Asked(filled, [], 0.25), "Cost: $0.2500.", "stand-in")


@pytest.fixture
def asker() -> Asker:
    return Asker()


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    path = tmp_path / "spending.jsonl"
    path.touch()
    return Ledger(path, "question", limit_usd=5)


@pytest.fixture
def page(asker: Asker, ledger: Ledger) -> Iterator[TestClient]:
    with TestClient(live_app(asker, ledger), PAGE) as client:
        yield client


def let_it_answer(page: TestClient, asker: Asker) -> None:
    assert page.portal
    page.portal.call(asker.may_answer.set)


def finished(page: TestClient, address: str) -> str:
    deadline = time.monotonic() + 10
    while (response := page.get(address)).status_code == 202:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert response.status_code == 200
    return response.text


def ask(page: TestClient, form: dict[str, str] | None = None) -> str:
    response = page.post(
        "/questions",
        data=form or FORM,
        headers=OWN,
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response.headers["location"]


def test_the_page_shows_that_it_works_and_then_the_answer(
    page: TestClient,
    asker: Asker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asker.may_answer.clear()

    address = ask(page)
    monkeypatch.setattr("sql_agent.page_server.monotonic", lambda: monotonic() + 42)
    waiting = page.get(address)
    let_it_answer(page, asker)

    assert waiting.status_code == 202
    assert waiting.headers["Seconds-Waited"] in {"42", "43"}
    assert "Working on it" in waiting.text
    text = finished(page, address)
    assert "<p>There are 60.</p>" in text
    assert "Cost: $0.2500." in text
    assert asker.typed == [Typed("How many customers?", "anna")]


def test_a_second_question_waits_for_the_first(page: TestClient, asker: Asker) -> None:
    asker.may_answer.clear()
    first = ask(page)

    second = page.post("/questions", data=FORM | {"question": "Two?"}, headers=OWN)
    let_it_answer(page, asker)

    assert second.status_code == 409
    assert "one question at a time" in second.text
    assert ">\nTwo?</textarea>" in second.text
    finished(page, first)
    assert len(asker.typed) == 1
    finished(page, ask(page))


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "https://other.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "http://127.0.0.1:8080.other.example"},
        {"Origin": "http://other.example", "Host": "other.example"},
        {"Origin": "http://127.0.0.1.other.example", "Host": "127.0.0.1.other.example"},
    ],
)
def test_another_website_cannot_ask(
    page: TestClient,
    asker: Asker,
    headers: dict[str, str],
) -> None:
    response = page.post("/questions", data=FORM, headers=headers)

    assert response.status_code == 403
    assert asker.typed == []


def test_a_name_that_only_leads_to_this_computer_gets_nothing(page: TestClient) -> None:
    assert page.get("/", headers={"Host": "other.example:8080"}).status_code == 403
    assert page.get("/", headers={"Host": "localhost:8080"}).status_code == 200


def test_opening_an_address_asks_nothing(page: TestClient, asker: Asker) -> None:
    page.get("/", params=FORM)

    opened = page.get("/questions", params=FORM)
    assert opened.status_code == 405
    assert opened.headers["allow"] == "POST"
    assert "There is nothing to show here." in opened.text
    assert page.get("/questions/unknown").status_code == 404
    assert asker.typed == []


@pytest.mark.parametrize("address", ["/", "/page.js", "/unknown"])
def test_every_answer_forbids_scripts_and_frames_from_elsewhere(
    page: TestClient,
    address: str,
) -> None:
    headers = page.get(address).headers

    policy = headers["content-security-policy"]
    assert "default-src 'none'; style-src 'self'; script-src 'self';" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy
    assert headers["cache-control"] == "no-store"


def test_the_page_loads_nothing_from_another_address(page: TestClient) -> None:
    addresses = re.findall(r'(?:src|href|action)="([^"]*)"', page.get("/").text)

    assert addresses
    assert all(re.match(r"/(?!/)", one) for one in addresses)
    files = [page.get(f"/{name}").text for name in ("page.css", "page.js", "icon.svg")]
    outside = "|".join(files).replace("http://www.w3.org/2000/svg", "")
    assert not re.search(r"url\(|@import|https?:", outside)


@pytest.mark.parametrize(
    ("form", "status", "problem"),
    [
        ({"question": " "}, 422, "The question is empty."),
        ({"question": "x" * 2001}, 422, "Write a question of at most 2000 characters."),
        ({"user": "Anna B"}, 422, "1 to 32 of the characters"),
        ({"question": "x" * 40_000}, 413, "The question is too long."),
    ],
)
def test_a_form_that_cannot_be_used_says_why_and_asks_nothing(
    page: TestClient,
    asker: Asker,
    form: dict[str, str],
    status: int,
    problem: str,
) -> None:
    response = page.post("/questions", data=FORM | form, headers=OWN)

    assert response.status_code == status
    assert problem in response.text
    assert asker.typed == []


def test_a_question_that_was_not_asked_says_why(
    page: TestClient,
    asker: Asker,
) -> None:
    asker.error = NotAskedError("anna has asked 20 questions today.")

    text = finished(page, ask(page))

    assert 'class="outcome not-asked"' in text
    assert "anna has asked 20 questions today." in text


def test_an_unknown_error_goes_to_the_log_and_not_to_the_page(
    page: TestClient,
    asker: Asker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    asker.error = RuntimeError("private")

    text = finished(page, ask(page))

    assert 'class="outcome stopped"' in text
    assert "private" not in text
    assert "private" in caplog.text


def test_only_the_latest_answers_are_kept(page: TestClient) -> None:
    addresses: list[str] = []
    for _ in range(KEPT_QUESTIONS + 1):
        addresses.append(ask(page))
        finished(page, addresses[-1])

    assert page.get(addresses[0]).status_code == 404
    assert page.get(addresses[1]).status_code == 200


@pytest.mark.parametrize("fails", [False, True])
def test_a_finished_question_takes_no_more_memory_than_the_text_of_its_rows(
    ledger: Ledger,
    caplog: pytest.LogCaptureFixture,
    *,
    fails: bool,
) -> None:
    caplog.set_level(logging.CRITICAL)
    columns = tuple(Column(name=f"c{n}", type="text") for n in range(100))

    async def ask_for_many_rows(_: Typed) -> Reply:
        rows = tuple(tuple(f"{n:x}" for n in range(a, a + 100)) for a in range(500))
        many = record(Result(columns=columns, rows=rows, cut=False))
        if fails:
            message = f"{len(many.sql)} characters"
            raise RuntimeError(message)
        stopped = Asked(Stopped("No."), [many], 0.25)
        return Reply(stopped, "Cost: $0.2500.", "stand-in")

    with TestClient(live_app(ask_for_many_rows, ledger), PAGE) as page:
        finished(page, ask(page))
        tracemalloc.start()
        try:
            text = [finished(page, ask(page)) for _ in range(3)][-1]
            gc.collect()
            taken, _ = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

    assert (">63</td>" in text) is not fails
    del text
    assert taken < 3 * 500_000


def test_a_large_answer_is_shown_in_part_and_can_be_read_in_full(
    ledger: Ledger,
) -> None:
    columns = tuple(Column(name=f"c{n}", type="text") for n in range(400))
    row: tuple[str | None, ...] = (None,) * 399
    rows = (*[(*row, None)] * 598, (*row, "7"), (*row, "x" * 5_000))
    many = record(Result(columns=columns, rows=rows, cut=False))
    sources = ("Query 1, row 599", "Query 1, row 600", "Query 2, every row")
    cells = (
        (Cell(1, 599, "c399"),),
        (Cell(1, 600, "c399"),),
        (Cell(2, None, "c0"),),
    )
    message = Answer(answer="7 [1], x [2] and none [3].", assumptions=())
    filled = Filled(message, sources, marked=cells)

    async def ask_for_many_rows(_: Typed) -> Reply:
        return Reply(Asked(filled, [many] * 8, 0.25), "Cost: $0.2500.", "stand-in")

    with TestClient(live_app(ask_for_many_rows, ledger), PAGE) as page:
        address = ask(page)
        text = finished(page, address)
        whole = page.get(f"{address}/whole")

    assert len(text) < 3_000_000
    for row_number in (599, 600):
        assert f'href="#cell-1-{row_number}-400"' in text
        assert f'id="cell-1-{row_number}-400"' in text
    assert text.count("This page shows 15 of 600 rows.") == 7
    assert text.count("This page shows 14 of 600 rows.") == 1
    assert text.count("Texts are cut after 1,000 characters.") == 1
    assert "There is no room" not in text
    assert f">{'x' * 1_000}…" in text
    assert "whole answer as JSON</a> has every row that the SQL service gave" in text
    assert f'<a href="{address}/whole">' in text
    saved = SavedAnswer.model_validate_json(whole.content)
    [*_, last] = saved.attempts
    assert isinstance(last, QueryRecord)
    assert last.answer == many.answer


def test_the_page_says_when_a_row_with_a_mark_has_no_room() -> None:
    columns = tuple(Column(name=f"c{n}", type="text") for n in range(300))
    rows = ((*("x" * 2_000,) * 299, "7"),) * 2
    marked = ((Cell(1, 2, "c299"),),)
    filled = Filled(Answer(answer="7 [1].", assumptions=()), ("Row 2",), marked=marked)

    text = saved_page(filled, [record(Result(columns=columns, rows=rows, cut=True))])

    assert "This page shows 0 of 2 rows. There is no room for 1 row with a" in text
    assert "The file that --saved names has every row that the SQL service gave" in text


def test_the_whole_answer_opens_again_as_what_it_was(
    page: TestClient,
    asker: Asker,
    tmp_path: Path,
) -> None:
    asker.may_answer.clear()
    address = ask(page)
    page.get(address)
    asked = datetime.now(UTC)
    let_it_answer(page, asker)
    finished(page, address)
    path = tmp_path / "answers.jsonl"
    path.write_bytes(page.get(f"{address}/whole").content)
    [saved] = read_answers(path)
    text = TestClient(saved_app([saved]), PAGE).get("/").text

    assert saved.asked_at < asked
    assert "with the\nmodel stand-in.</p>" in text
    assert "Cost: $0.2500" in text
    assert "Scripted" not in text
    assert "Nothing was paid." not in text


def test_an_answer_saved_without_a_model_does_not_say_that_nothing_was_paid(
    tmp_path: Path,
) -> None:
    asked = Asked(Stopped("The time was up."), [], 0.25)
    saved = SavedAnswer.of(asked, "How many?", NOW, None)
    path = tmp_path / "answers.jsonl"
    path.write_text(saved.model_dump_json(exclude={"scripted"}), encoding="utf-8")

    text = TestClient(saved_app(read_answers(path)), PAGE).get("/").text

    assert "say with which model, or if a model was asked." in text
    assert "Cost: $0.2500" in text
    assert "Scripted" not in text
    assert "Nothing was paid." not in text


def test_an_answer_is_gone_after_its_time(
    page: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = ask(page)
    finished(page, kept)
    monkeypatch.setattr("sql_agent.page_server.KEPT_SECONDS", 0)

    gone = ask(page)
    time.sleep(0.05)

    assert KEPT_SECONDS == 3600
    assert page.get(gone).status_code == 404
    assert page.get(kept).status_code == 200


def test_stopping_the_page_stops_the_question(asker: Asker, ledger: Ledger) -> None:
    asker.may_answer.clear()

    async def ask_and_stop() -> bool:
        app = live_app(asker, ledger)
        transport = httpx2.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=transport, base_url=PAGE) as client,
        ):
            await client.post("/questions", data=FORM, headers=OWN)
            await asyncio.sleep(0)
        return asker.was_stopped

    assert asyncio.run(ask_and_stop())


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the agent runs on macOS and Linux",
)
def test_a_user_at_the_limit_is_refused_and_another_is_answered(
    monkeypatch: pytest.MonkeyPatch,
    ledger: Ledger,
) -> None:
    monkeypatch.setattr("sql_agent.sql_service.QueryRunner", DatabaseStandIn)
    transport = httpx2.ASGITransport(app=create_app())

    def client_of(url: str, _user: str) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport, base_url=url)

    monkeypatch.setattr("sql_agent.command.http_client", client_of)
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    anna = replace(ledger, daily=DailyLimit("anna", QUESTIONS_PER_DAY, USD_PER_DAY))
    for _ in range(QUESTIONS_PER_DAY):
        anna.settle(anna.reserve("model", 0), "model", 0)

    with serve_fake_model([GOOD_QUERY, say(ANSWER)]) as api:
        monkeypatch.setenv(ADDRESS_VARIABLE, api.url)
        given = argparse.Namespace(service="http://service", model=DEFAULT_MODEL)
        with TestClient(live_app(asker_for(given, ledger), ledger), PAGE) as client:
            refused = finished(client, ask(client))
            asked_before = len(api.model_requests)
            answered = finished(client, ask(client, FORM | {"user": "bo"}))

    assert "The user anna has asked 50 questions in the last 24 hours" in refused
    assert asked_before == 0
    assert "There are 60 customers" in answered


def test_text_from_the_model_the_user_and_the_database_is_never_markup() -> None:
    result = Result(
        columns=(Column(name=HOSTILE, type="text"),),
        rows=((HOSTILE,),),
        cut=False,
    )
    filled = Filled(
        Answer(answer=f"{HOSTILE} [1] [99]", assumptions=(HOSTILE,)),
        (HOSTILE,),
        (Doubt("x", 1, HOSTILE),),
        marked=((Cell(1, 1, HOSTILE),),),
    )
    attempts = [
        record(result, HOSTILE),
        record(Failure(outcome="failed", message=HOSTILE)),
        ServiceError(HOSTILE),
    ]

    text = saved_page(filled, attempts, question=HOSTILE, model=HOSTILE)

    assert text.count("<script") == 1
    assert "onclick=y>" not in text
    assert text.count(escape(HOSTILE)) == 13
    assert "</a> [99]</p>" in text


def test_a_long_number_in_brackets_is_shown_as_text() -> None:
    reason = f"There is no row [{LONG_NUMBER}]."

    assert reason in saved_page(Filled(NoAnswer(reason=reason)))


def test_characters_that_steer_a_text_are_written_out() -> None:
    text = saved_page(Stopped("a\u202eb\x1b\x00"))

    assert "a\\u202eb\\x1b\\x00" in text


def test_a_mark_leads_to_its_source_and_the_source_to_its_cell() -> None:
    filled = Filled(
        Answer(answer="There are 60 [1].", assumptions=()),
        ("Query 1, row 1, n",),
        marked=((Cell(1, 1, "n"),),),
    )

    text = saved_page(filled, [record(SIXTY)])

    assert '60 <a class="mark" href="#source-1" data-marks="1">[1]</a>.' in text
    assert '<li id="source-1"' in text
    assert '<a href="#cell-1-1-1">Query 1, row 1, n</a>' in text
    assert '<td class="number cited" id="cell-1-1-1" data-marks="1">60\n' in text


@pytest.mark.parametrize(
    ("message", "kind", "title"),
    [
        (Answer(answer="Yes.", assumptions=()), "answer", "Answer"),
        (QuestionBack(question="Which year?"), "question", "The agent asks"),
        (NoAnswer(reason="No such view."), "no-answer", "No answer"),
    ],
)
def test_each_outcome_has_its_own_look(
    message: Handover,
    kind: str,
    title: str,
) -> None:
    text = saved_page(Filled(message))

    assert f'class="outcome {kind}"' in text
    assert f'<h2 id="outcome">{title}</h2>' in text


@pytest.mark.parametrize(
    ("place", "source", "link", "cells"),
    [
        (
            "{1.total customers}",
            "Query 1, every row, total",
            "column-1-2",
            TOTALS,
        ),
        (
            "{1.2.total customers}",
            "Query 1, every row, total",
            "column-1-2",
            TOTALS,
        ),
        (
            "{share 1.1.n 1.1.total}",
            (
                "Share in percent, with the last one as the whole: query 1, row 1,"
                " n = 20; query 1, every row, total = 60"
            ),
            "cell-1-1-1",
            ["cell-1-1-1", *TOTALS],
        ),
    ],
    ids=["without a row", "with a row", "the whole of a share"],
)
def test_a_value_of_every_row_is_marked_in_every_row(
    place: str,
    source: str,
    link: str,
    cells: list[str],
) -> None:
    columns = tuple(Column(name=name, type="int8") for name in ("n", "total"))
    rows = (("20", "60"), ("30", "60"), ("10", "60"))
    attempt = record(Result(columns=columns, rows=rows, cut=False))
    message = Answer(answer=f"{place} in all.", assumptions=()).model_dump_json()
    tools = QuestionTools(SqlService(http_client("http://service")), [attempt])

    text = saved_page(read_handover(message, "How many?", tools), [attempt])

    marked = re.findall(r'<td [^>]*id="([^"]+)" data-marks="1">', text)
    assert sorted(marked) == cells
    assert f'<a href="#{link}">{source}</a>' in text
    assert '<th scope="col" id="column-1-2" class="number">total</th>' in text


def test_a_stop_shows_every_query_also_those_that_did_not_work() -> None:
    attempts = [
        record(Failure(outcome="rejected", message="Only SELECT."), "DELETE FROM a"),
        record(Result(columns=SIXTY.columns, rows=SIXTY.rows, cut=True), "SELECT 60"),
        ServiceError("The SQL service does not answer."),
    ]

    text = saved_page(Stopped("The time was up."), attempts)

    assert 'class="outcome stopped"' in text
    assert "Query 1: rejected" in text
    assert "<code>DELETE FROM a</code>" in text
    assert "Query 2: 1 row, cut" in text
    assert "stopped after 1 row" in text
    assert "The SQL service does not answer." in text


def test_a_saved_answer_says_when_and_with_which_model() -> None:
    text = saved_page(Stopped("The time was up."))

    assert "Saved answer." in text
    assert "28 December 2026, 09:30 UTC" in text
    assert "claude-opus-5-6" in text
    assert "<form" not in text


@pytest.mark.parametrize(
    ("attempts", "has_table"),
    [
        ([], False),
        ([record(Failure(outcome="rejected", message="Only SELECT."))], False),
        ([record(Failure(outcome="failed", message="No.")), record(SIXTY)], True),
    ],
    ids=["no query", "a rejected query", "a failed query and one that ran"],
)
def test_a_scripted_answer_cannot_pass_for_a_real_one(
    attempts: list[QueryRecord],
    *,
    has_table: bool,
) -> None:
    text = saved_page(Stopped("The time was up."), attempts, model=None)

    assert "Scripted, not a real answer." in text
    assert "Nothing was paid." in text
    assert "Saved answer." not in text
    assert ("Each table shows what its query gave." in text) == has_table


def test_the_saved_answers_in_the_repository_all_show() -> None:
    answers = read_answers(SAVED)
    client = TestClient(saved_app(answers), PAGE)

    for number, saved in enumerate(answers, start=1):
        text = client.get(f"/saved/{number}").text
        assert f'<p class="asked">{escape(saved.question)}</p>' in text
    assert client.get(f"/saved/{len(answers) + 1}").status_code == 404
    assert client.get("/saved/0").status_code == 404
    assert client.get(f"/saved/{LONG_NUMBER}").status_code == 404
    assert client.post("/questions", data=FORM, headers=OWN).status_code == 404


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (None, "cannot be read"),
        ("", "has no saved answers"),
        ('\n{"question": 1}\n', "Line 2 of .* Remove that line to see the others"),
    ],
)
def test_a_file_without_saved_answers_stops_the_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    content: str | None,
    problem: str,
) -> None:
    path = tmp_path / "answers.jsonl"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(sys, "argv", ["sql-agent-page", f"--saved={path}"])

    with pytest.raises(SystemExit, match=problem):
        main()


def test_a_blank_line_does_not_hide_the_saved_answers(tmp_path: Path) -> None:
    path = tmp_path / "answers.jsonl"
    first, *others = SAVED.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([first, b"\n", *others, b"\r\n"]))

    answers = [one.as_line() for one in read_answers(path)]
    assert answers == [one.as_line() for one in read_answers(SAVED)]


def run_page(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> str:
    monkeypatch.setattr(sys, "argv", ["sql-agent-page", *arguments])
    with pytest.raises(SystemExit) as stop:
        main()
    return str(stop.value)


def test_a_port_that_is_taken_says_how_to_name_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        stop = run_page(monkeypatch, f"--saved={SAVED}", f"--port={port}")

    assert re.fullmatch(
        rf"The page cannot use port {port} at 127\.0\.0\.1: [^()]+\."
        r" Name another port with --port\.",
        stop,
    )


@pytest.mark.parametrize(
    ("argument", "advice"),
    [
        ("--host=192.0.2.1", "Name another address with --host."),
        ("--port=80000", "a port is a number from 0 to 65535"),
    ],
)
def test_an_address_that_cannot_be_used_says_what_to_change(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argument: str,
    advice: str,
) -> None:
    stop = run_page(monkeypatch, f"--saved={SAVED}", "--port=0", argument)

    assert advice in stop + capsys.readouterr().err


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_the_address_that_is_printed_shows_the_page(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    host: str,
) -> None:
    monkeypatch.setattr("uvicorn.Server.run", Mock())
    arguments = [f"--saved={SAVED}", "--port=0", f"--host={host}"]
    monkeypatch.setattr(sys, "argv", ["sql-agent-page", *arguments])

    main()

    [address] = re.findall(r"The page is at (\S+)", capsys.readouterr().out)
    assert TestClient(saved_app(read_answers(SAVED)), address).get("/").is_success


def test_an_address_that_the_page_refuses_is_not_called_the_page(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("uvicorn.Server.run", Mock())
    arguments = [f"--saved={SAVED}", "--port=0", "--host=0.0.0.0"]
    monkeypatch.setattr(sys, "argv", ["sql-agent-page", *arguments])

    main()

    assert "only when it is asked for as 127.0.0.1" in capsys.readouterr().out


def test_save_is_not_read_as_saved(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert run_page(monkeypatch, f"--save={tmp_path / 'missing'}") == "2"
    assert "unrecognized arguments: --save=" in capsys.readouterr().err


def test_help_names_the_variable_with_the_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_page(monkeypatch, "--help") == "0"
    assert KEY_VARIABLE in capsys.readouterr().out


def test_the_page_for_new_questions_needs_a_key(
    monkeypatch: pytest.MonkeyPatch,
    ledger: Ledger,
) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    arguments = ["sql-agent-page", f"--spending={ledger.path}"]
    monkeypatch.setattr(sys, "argv", arguments)

    with pytest.raises(SystemExit, match=f"{KEY_VARIABLE} is not set"):
        main()
