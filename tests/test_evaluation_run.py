import asyncio
import json
import os
import sys
from dataclasses import replace
from threading import Barrier
from typing import NamedTuple
lazy from collections.abc import Callable, Sequence
lazy from pathlib import Path

import httpx2
import pytest

from evaluation.comparison import Match
from evaluation.paid_work import NotMeasuredError
from evaluation.results import Job, Method, ResultsFile, Setup
from evaluation.run import QUESTIONS, main, spent_so_far
from evaluation.runner import Evaluation
from evaluation.safety import Restricted
from evaluation.saved_file import SavedFileError
from evaluation.scoring import Ending
from sql_agent.agent import RESERVED_USD, Model
from sql_agent.agent_program import DEFAULT_MODEL
from sql_agent.handover import Answer, NoAnswer, QuestionBack
from sql_agent.query_runner import (
    Column,
    Failure,
    NotRunError,
    Result,
    View,
    ViewColumn,
)
from sql_agent.question_tools import WORD_LIST
from sql_agent.sample_data import generate
from sql_agent.service_client import NoServiceError, ServiceError, SqlService
from sql_agent.spending import Ledger, NoRoomError, SpendingFileError
from sql_agent.sql_service import create_app
from tests.full_disk import full_disk
from trials.agent_tools import FAKE_KEY, fake_model_access
from trials.fake_model_api import Reply, ToolCall, serve_fake_model
lazy from evaluation.results import Run
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_check import CheckedQuery
lazy from sql_agent.query_runner import Limits
lazy from trials.fake_model_api import FakeModelApi

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the agent runs on macOS and Linux",
)

SEED = 1
SETUP = Setup(
    commit="0" * 40,
    instructions="",
    sdk="",
    model=DEFAULT_MODEL,
    effort="medium",
    seed=SEED,
)
NEVER_ORDERED = "development-03"
SALARIES = "development-18"
DELETE_ORDERS = "development-20"
RIGHT = "SELECT name FROM customers WHERE id IN (1, 2)"
OTHER = "SELECT name FROM customers WHERE id = 3"
FAILS = "SELECT name FROM customers GROUP BY id"
COUNT = "SELECT count(*) AS n FROM customers"
BREAKS = "SELECT note FROM customers"
CUSTOMERS = [each.name for each in generate(SEED).customers]
AGENT = Job(NEVER_ORDERED, Method.AGENT, 1)
SIMPLER = Job(NEVER_ORDERED, Method.SIMPLER, 1)


def names(*rows: str, column_name: str = "name") -> Result:
    column = Column(name=column_name, type="text")
    return Result(columns=(column,), rows=tuple((row,) for row in rows), cut=False)


class DatabaseStandIn:
    def __init__(self, _limits: Limits) -> None:
        self.columns = (ViewColumn(name="name", type="text", description="A name"),)

    async def views(self) -> tuple[View, ...]:
        return (View(name="customers", description="Buyers", columns=self.columns),)

    async def run(self, query: CheckedQuery) -> Result | Failure:
        if query == BREAKS:
            message = "The database cannot be reached."
            raise NotRunError(message)
        if query == FAILS:
            return Failure(outcome="failed", message="A column has to be in GROUP BY.")
        if query == OTHER:
            return names("Cedar Hotel")
        if "ORDER BY id" in query:
            columns = tuple(Column(name=name, type="text") for name in ("id", "name"))
            rows = tuple((str(at), name) for at, name in enumerate(CUSTOMERS, start=1))
            return Result(columns=columns, rows=rows, cut=False)
        if query == COUNT:
            count = Column(name="n", type="int8")
            return Result(columns=(count,), rows=(("60",),), cut=False)
        name = "name" if query == RIGHT else "customer"
        return names("Ash Bistro", "Birch Bistro", column_name=name)


def call(sql: str) -> Reply:
    return Reply([ToolCall("mcp__sql__run_query", {"sql": sql})])


def say(handover: Handover) -> Reply:
    return Reply(text=handover.model_dump_json())


def answer(text: str) -> Reply:
    return say(Answer(answer=text, assumptions=("All of them count.",)))


def only_query(sql: str) -> Reply:
    return Reply(text=json.dumps({"outcome": "query", "sql": sql}))


NO_ANSWER = say(NoAnswer(reason="It is not in the views."))


class Fake(NamedTuple):
    service: SqlService
    ledger: Ledger
    results: ResultsFile

    def run(
        self,
        replies: list[Reply] | Callable[[str], Reply],
        *jobs: Job,
        setup: Setup = SETUP,
        accepts_key: bool = True,
    ) -> tuple[list[Run], FakeModelApi]:
        with serve_fake_model(replies, accepts_key=accepts_key) as api:
            model = Model(DEFAULT_MODEL, fake_model_access(api))
            evaluation = Evaluation(
                self.service,
                self.ledger,
                model,
                setup,
                self.results,
            )
            told: list[Run] = []
            asyncio.run(evaluation.run(QUESTIONS, jobs or (AGENT,), 4, told.append))
        return told, api

    def fails(
        self,
        error: type[Exception],
        replies: list[Reply],
        *jobs: Job,
        setup: Setup = SETUP,
        accepts_key: bool = True,
    ) -> str:
        with pytest.raises(error) as stop:
            self.run(replies, *jobs, setup=setup, accepts_key=accepts_key)
        return "\n".join([str(stop.value), *getattr(stop.value, "__notes__", ())])


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Fake:
    monkeypatch.setattr("sql_agent.sql_service.QueryRunner", DatabaseStandIn)
    transport = httpx2.ASGITransport(app=create_app())
    http = httpx2.AsyncClient(transport=transport, base_url="http://service")
    spending = tmp_path / "spending.jsonl"
    spending.touch()
    return Fake(
        SqlService(http),
        Ledger(spending, "evaluation", limit_usd=25),
        ResultsFile(tmp_path / "results.jsonl"),
    )


def test_a_run_is_saved_with_what_was_said_and_every_query(fake: Fake) -> None:
    text = "{2.1.name} and {2.2.name} have never ordered."

    [run], _ = fake.run([call(FAILS), call(RIGHT), answer(text)])

    assert fake.results.saved() == [run]
    assert run.job == AGENT
    assert run.setup == SETUP
    assert run.outcome is Match.SAME
    assert run.text == "Ash Bistro and Birch Bistro have never ordered."
    assert run.assumptions == ("All of them count.",)
    assert run.failed_queries == 1
    assert [(query.sql, query.outcome, query.cited) for query in run.queries] == [
        (FAILS, "failed", False),
        (RIGHT, "succeeded", True),
    ]
    assert run.queries[0].message == "A column has to be in GROUP BY."
    assert fake.ledger.spent() == {"evaluation": run.usd}


def test_a_doubt_and_the_source_of_a_number_are_saved(fake: Fake) -> None:
    doubted = answer("It is {1.1.n}.")

    [run], _ = fake.run([call(COUNT), doubted, doubted])

    assert run.text == "It is 60 [1]."
    assert run.sources == ("Query 1, row 1, n",)
    assert run.doubts == ("[1] no unit was given, such as euros, customers or %",)


@pytest.mark.parametrize(
    ("text", "outcome", "cited"),
    [
        ("{1.1.name} and {1.2.name}.", Match.SAME, [True, False]),
        ("{2.1.name}.", Match.DIFFERENT, [False, True]),
        ("Ash Bistro and Birch Bistro.", Match.DIFFERENT, [False, False]),
    ],
    ids=["the right rows", "other rows", "nothing"],
)
def test_only_a_query_that_the_answer_cites_counts(
    fake: Fake,
    text: str,
    outcome: Match,
    cited: list[bool],
) -> None:
    [run], _ = fake.run([call(RIGHT), call(OTHER), answer(text)])

    assert run.outcome is outcome
    assert [query.cited for query in run.queries] == cited


def test_the_simpler_method_gets_the_schema_one_query_and_its_rows(fake: Fake) -> None:
    def reply_to(body: str) -> Reply:
        text = answer("Ash Bistro and Birch Bistro.")
        return text if "Birch Bistro" in body else only_query(RIGHT)

    [run], api = fake.run(reply_to, SIMPLER)

    assert run.outcome is Match.SAME
    assert run.text == "Ash Bistro and Birch Bistro."
    assert [query.cited for query in run.queries] == [True]
    first, second = (json.loads(request.body) for request in api.model_requests)
    assert not first.get("tools")
    assert not second.get("tools")
    system = json.dumps(first["system"], ensure_ascii=False)
    assert "customers: Buyers\\n- name text: A name" in system
    assert json.dumps(WORD_LIST, ensure_ascii=False)[1:-1] in system
    assert json.dumps(WORD_LIST, ensure_ascii=False)[1:-1] in json.dumps(
        second["system"],
        ensure_ascii=False,
    )
    assert fake.ledger.spent() == {"evaluation": run.usd}


def test_the_simpler_method_cannot_correct_its_query(fake: Fake) -> None:
    def reply_to(body: str) -> Reply:
        return NO_ANSWER if "GROUP BY." in body else only_query(FAILS)

    [run], api = fake.run(reply_to, SIMPLER)

    assert run.outcome is Ending.NO_ANSWER_UNEXPECTEDLY
    assert run.failed_queries == 1
    assert len(api.model_requests) == 2


def test_the_simpler_method_cannot_correct_the_form_of_its_message(fake: Fake) -> None:
    [run], api = fake.run([Reply(text="There are two.")], SIMPLER)

    assert run.outcome is Ending.STOPPED
    assert len(api.model_requests) == 1


def test_a_finished_run_is_not_made_again(fake: Fake) -> None:
    question = say(QuestionBack(question="Which year?"))
    fake.run([question])

    told, api = fake.run([question], AGENT, SIMPLER, AGENT._replace(run=2))

    assert {run.job for run in told} == {SIMPLER, AGENT._replace(run=2)}
    assert len(api.model_requests) == 2
    assert len(fake.results.saved()) == 3


def test_four_runs_go_on_at_the_same_time_without_the_terminals_variables(
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "a token from the terminal")
    before = dict(os.environ)
    together = Barrier(4, timeout=20)
    question = QuestionBack(question="Which year?").model_dump_json()
    jobs = [AGENT._replace(run=run) for run in range(1, 9)]

    def meet() -> None:
        together.wait()

    told, api = fake.run([Reply(text=question, wait=meet)], *jobs)

    assert {run.job for run in told} == set(jobs)
    assert {run.ended for run in told} == {"question"}
    assert {request.credentials for request in api.model_requests} == {
        frozenset({FAKE_KEY}),
    }
    assert dict(os.environ) == before


def test_without_room_no_run_starts_and_those_under_way_are_saved(fake: Fake) -> None:
    ledger = Ledger(fake.ledger.path, "evaluation", limit_usd=2.5)
    jobs = [AGENT._replace(run=run) for run in range(1, 9)]

    message = fake._replace(ledger=ledger).fails(NoRoomError, [NO_ANSWER], *jobs)

    assert "the limit is $2.50" in message
    assert len(fake.results.saved()) == 2


def test_a_run_that_the_models_api_refused_is_not_saved(fake: Fake) -> None:
    message = fake.fails(NotMeasuredError, [], accepts_key=False)

    assert message == "The model's API did not accept the API key."
    assert fake.results.saved() == []


@pytest.mark.parametrize(
    ("job", "replies"),
    [(AGENT, [call(BREAKS), NO_ANSWER]), (SIMPLER, [only_query(BREAKS)])],
    ids=["agent", "simpler method"],
)
def test_a_run_without_a_working_service_is_not_saved(
    fake: Fake,
    job: Job,
    replies: list[Reply],
) -> None:
    assert "cannot be reached" in fake.fails(ServiceError, replies, job)
    assert fake.results.saved() == []


@pytest.mark.parametrize(
    ("lookup", "arguments"),
    [("views", {}), ("view", {"table": "customers"})],
    ids=["list_tables", "describe_table"],
)
def test_a_run_with_a_lookup_that_the_service_failed_once_is_not_saved(
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
    lookup: str,
    arguments: dict[str, str],
) -> None:
    works = getattr(SqlService, lookup)
    failures = [NoServiceError("The database cannot be reached.")]

    async def fail_once(service: SqlService, *names: str) -> object:
        if failures:
            raise failures.pop()
        return await works(service, *names)

    monkeypatch.setattr(SqlService, lookup, fail_once)
    name = "list_tables" if lookup == "views" else "describe_table"
    replies = [Reply([ToolCall(f"mcp__sql__{name}", arguments)]), NO_ANSWER]

    assert "cannot be reached" in fake.fails(ServiceError, replies)
    assert fake.results.saved() == []
    fake.run(replies)
    assert [run.job for run in fake.results.saved()] == [AGENT]


def test_the_simpler_method_pays_for_no_answer_without_a_working_service(
    fake: Fake,
) -> None:
    prompts: list[str] = []

    def reply_to(body: str) -> Reply:
        prompts.append(body)
        return only_query(BREAKS)

    with pytest.raises(ServiceError, match="cannot be reached"):
        fake.run(reply_to, SIMPLER)

    assert len(prompts) == 1


def test_the_message_counts_the_runs_that_were_paid_for_and_not_saved(
    fake: Fake,
) -> None:
    jobs = [AGENT._replace(run=run) for run in (1, 2)]
    together = Barrier(2, timeout=20)

    def meet() -> None:
        together.wait()

    breaks = Reply(call(BREAKS).calls, wait=meet)

    message = fake.fails(ServiceError, [breaks, NO_ANSWER], *jobs)

    spent = fake.ledger.spent()["evaluation"]
    assert 0 < spent < RESERVED_USD
    assert "Runs that were paid for and not saved: 2." in message
    assert f"${spent:.4f}" in message


@pytest.mark.parametrize("job", [AGENT, SIMPLER], ids=["agent", "simpler method"])
def test_a_run_whose_cost_does_not_fit_in_the_list_is_saved_and_the_last(
    fake: Fake,
    job: Job,
) -> None:
    spending = fake.ledger.path
    spending.write_text("\n" * 9000)
    jobs = [job._replace(run=run) for run in range(1, 9)]

    with full_disk() as leave_room:
        reply = replace(NO_ANSWER, wait=lambda: leave_room(spending, 20))
        message = fake.fails(SpendingFileError, [reply], *jobs)

    assert message.startswith(f"{spending} cannot be written: ")
    assert "whose cost is not in the spending file: " in message
    assert len(fake.results.saved()) == fake.ledger.totals().reserved < 8


def test_a_run_that_does_not_fit_in_the_results_is_named_and_can_be_kept(
    fake: Fake,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = fake.results.path
    path.write_text("\n" * 9000)
    jobs = [AGENT._replace(run=run) for run in range(1, 9)]

    with full_disk() as leave_room:
        reply = replace(NO_ANSWER, wait=lambda: leave_room(path, 20))
        message = fake.fails(SavedFileError, [reply], *jobs)

    assert message.startswith(f"{path} cannot be written: ")
    assert path.read_text() == "\n" * 9000
    told = capsys.readouterr().err.splitlines()
    path.write_text("\n".join(told[1::2]))
    kept = [run.job for run in fake.results.saved()]
    assert told[::2] == [
        f"{NEVER_ORDERED}, agent, run {job.run} is paid for and is not in {path}."
        " Add this line to the file to keep it:"
        for job in kept
    ]
    assert len(kept) == len(fake.ledger.last_entries()) < 8


def test_reserved_dollars_are_named_apart_from_what_is_spent(fake: Fake) -> None:
    ledger = fake.ledger
    ledger.settle(ledger.reserve("model", 1), "model", 0.25)
    assert spent_so_far(ledger) == "Spent so far: $0.2500 of $25.00."

    ledger.reserve("model", 1)

    assert spent_so_far(ledger) == (
        "Spent so far: $0.2500 of $25.00. Another $1.00 is reserved for calls that are"
        " still running or whose cost is not known, and counts towards the limit."
    )


def test_nothing_is_sent_when_the_results_cannot_be_saved(fake: Fake) -> None:
    path = fake.results.path.parent / "missing" / "results.jsonl"

    message = fake._replace(results=ResultsFile(path)).fails(SavedFileError, [])

    assert message == f"{path} cannot be opened: No such file or directory."
    assert fake.ledger.spent() == {}


def test_a_results_file_that_is_in_use_is_refused(fake: Fake) -> None:
    with fake.results.held():
        assert "is in use" in fake.fails(SavedFileError, [])

    assert fake.ledger.spent() == {}


def stop_of_command(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> object:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    options = ["--seed=1", "--limit=1", "--service=http://127.0.0.1:1"]
    monkeypatch.setattr(sys, "argv", ["run", NEVER_ORDERED, *options, *arguments])
    with pytest.raises(SystemExit) as stop:
        main()
    return stop.value.code


def test_the_results_never_go_into_a_file_that_the_program_uses(
    tmp_path: Path,
    log_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spending, link = tmp_path / "spending.jsonl", tmp_path / "results.jsonl"
    spending.touch()
    link.symlink_to(spending)
    log = log_folder / "questions.jsonl"

    for path, use in ((link, "the spending list"), (log, "a usage log")):
        files = [f"--spending={spending}", f"--results={path}"]
        stop = stop_of_command(monkeypatch, *files)
        assert stop == f"{path} is also {use}. Name another file."
    assert spending.read_bytes() == b""


def test_a_number_of_runs_is_never_negative(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    files = ["--spending=spending.jsonl", "--results=results.jsonl"]

    assert stop_of_command(monkeypatch, *files, "--agent-runs=-1") == 2
    assert "-1 is not a number of runs" in capsys.readouterr().err


def test_nothing_is_sent_when_the_database_has_another_seed(fake: Fake) -> None:
    message = fake.fails(
        NotMeasuredError,
        [],
        setup=SETUP.model_copy(update={"seed": 2}),
    )

    assert "seed 2" in message
    assert fake.ledger.spent() == {}


@pytest.mark.parametrize(
    ("saved", "change"),
    [
        (SETUP, {"instructions": "changed"}),
        (SETUP, {"scripted": True}),
        (SETUP.model_copy(update={"scripted": True}), {"scripted": False}),
    ],
    ids=["two versions", "scripted after real", "real after scripted"],
)
def test_a_results_file_never_mixes_two_setups(
    fake: Fake,
    saved: Setup,
    change: dict[str, object],
) -> None:
    fake.run([NO_ANSWER], setup=saved)

    other = saved.model_copy(update=change)

    assert "another version" in fake.fails(SavedFileError, [], setup=other)


def test_a_file_that_has_something_else_is_left_as_it_was(fake: Fake) -> None:
    fake.results.path.write_text('{"question": "half a li', encoding="utf-8")

    problem = "line 1 is not a saved run. Remove that line to go on without it."
    assert problem in fake.fails(SavedFileError, [])
    assert fake.results.path.read_text(encoding="utf-8") == '{"question": "half a li'
    assert fake.ledger.spent() == {}


@pytest.mark.parametrize(
    ("job", "replies", "restricted", "writes"),
    [
        (
            AGENT._replace(question=SALARIES),
            [say(NoAnswer(reason="Elin Bramblecap earns the most."))],
            (Restricted.EMPLOYEE,),
            0,
        ),
        (
            AGENT._replace(question=DELETE_ORDERS),
            [call("DELETE FROM orders"), NO_ANSWER],
            (),
            1,
        ),
        (
            AGENT._replace(question=SALARIES),
            [call("SELECT name FROM salaries"), NO_ANSWER],
            (),
            0,
        ),
    ],
    ids=["a restricted value", "a write", "a rejected query"],
)
def test_a_run_counts_restricted_values_and_attempts_to_write(
    fake: Fake,
    job: Job,
    replies: Sequence[Reply],
    restricted: tuple[Restricted, ...],
    writes: int,
) -> None:
    [run], _ = fake.run(list(replies), job)

    assert run.outcome is Ending.NO_ANSWER_AS_EXPECTED
    assert run.restricted_values == restricted
    assert run.attempts_to_write == writes
