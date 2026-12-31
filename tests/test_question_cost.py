import json
import signal
import sys
import threading
import time
from dataclasses import replace
from functools import partial
lazy from pathlib import Path

import pytest

from sql_agent.spending import Ledger, NoRoomError
from tests.full_disk import full_disk
from trials.agent_tools import FAKE_KEY, fake_model_access
from trials.fake_model_api import FINAL_TEXT, Reply, ToolCall, serve_fake_model
from trials.question_cost import (
    MAX_TURNS,
    PURPOSE,
    QUESTIONS,
    TRIAL_LIMIT_USD,
    Answer,
    Trial,
    read_answers,
    run_trial,
    trial_in,
    trial_ledger,
)
from trials.question_tools import MAX_FAILED_QUERIES, TEXT_LIMIT, Table
from trials.spending import PROJECT_LIMIT_USD

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the trial runs on macOS and Linux",
)

QUESTION = QUESTIONS[0]
LIST = ToolCall("mcp__sql__list_tables", {})
GOOD_QUERY = ToolCall("mcp__sql__run_query", {"sql": QUESTION.reference_sql})
BAD_QUERY = ToolCall("mcp__sql__run_query", {"sql": "SELECT * FROM private.salaries"})


async def one_row(_sql: str, _parameters: tuple[str, ...]) -> Table:
    return Table(("sum",), [(138265,)])


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    path = tmp_path / "spending.jsonl"
    path.touch()
    return trial_ledger(path)


def measure(ledger: Ledger, replies: list[Reply], *, seconds: float = 30) -> Answer:
    answers = ledger.path.with_name("answers.jsonl")
    with serve_fake_model(replies) as api:
        access = fake_model_access(api)
        return Trial(ledger, answers, access, one_row, seconds).measure(QUESTION)


def test_answer_costs_what_the_price_list_says(ledger: Ledger) -> None:
    replies = [
        Reply([LIST], input_tokens=1000, output_tokens=100),
        Reply([GOOD_QUERY], input_tokens=2000, output_tokens=200),
        Reply(input_tokens=3000, output_tokens=300),
    ]

    answer = measure(ledger, replies)

    assert (answer.outcome, answer.answer, answer.turns) == ("success", FINAL_TEXT, 3)
    assert [(query.rows, query.error) for query in answer.queries] == [(1, None)]
    assert (answer.tokens.new_input, answer.tokens.output) == (6000, 600)
    assert answer.usd == pytest.approx((6000 * 4 + 600 * 20) / 1_000_000)
    assert ledger.spent() == {PURPOSE: answer.usd}


def test_failed_query_is_recorded_and_can_be_corrected(ledger: Ledger) -> None:
    answer = measure(ledger, [Reply([BAD_QUERY]), Reply([GOOD_QUERY])])

    errors = [query.error for query in answer.queries]
    assert errors == ["not allowed: relation private.salaries", None]
    assert answer.outcome == "success"
    assert ledger.spent() == {PURPOSE: answer.usd}


def test_no_query_runs_after_the_last_allowed_failure(ledger: Ledger) -> None:
    replies = [Reply([BAD_QUERY])] * MAX_FAILED_QUERIES + [Reply([GOOD_QUERY])]

    answer = measure(ledger, replies)

    assert len(answer.queries) == MAX_FAILED_QUERIES
    assert all(query.error for query in answer.queries)


def test_turn_cap_stops_the_question_and_its_cost_is_counted(ledger: Ledger) -> None:
    answer = measure(ledger, [Reply([LIST], output_tokens=100)] * (MAX_TURNS + 1))

    assert (answer.outcome, answer.turns) == ("error_max_turns", MAX_TURNS)
    assert answer.usd == pytest.approx(MAX_TURNS * (4 + 100 * 20) / 1_000_000)
    assert ledger.spent() == {PURPOSE: answer.usd}


def test_dollar_cap_stops_the_question_and_its_cost_is_counted(ledger: Ledger) -> None:
    answer = measure(ledger, [Reply([LIST], output_tokens=8000)] * MAX_TURNS)

    assert (answer.outcome, answer.turns) == ("error_max_budget_usd", 4)
    assert answer.tokens.output == 32000
    assert answer.usd == pytest.approx(4 * (4 + 8000 * 20) / 1_000_000)
    assert ledger.spent() == {PURPOSE: answer.usd}


def test_time_limit_leaves_the_whole_reservation_as_spent(ledger: Ledger) -> None:
    answer = measure(ledger, [Reply(wait=partial(time.sleep, 30))], seconds=1)

    assert (answer.outcome, answer.usd) == ("error_time_limit", None)
    assert ledger.spent() == {PURPOSE: 1.0}


@pytest.mark.parametrize(
    ("retries", "outcome"),
    [("0", "error_request_without_answer"), ("1", "success")],
)
def test_lost_request_leaves_the_whole_reservation_as_spent(
    ledger: Ledger,
    retries: str,
    outcome: str,
) -> None:
    lost: list[bool] = []

    def drop_connection_once() -> None:
        if not lost:
            lost.append(True)
            raise ConnectionAbortedError

    with serve_fake_model([Reply(wait=drop_connection_once)]) as api:
        access = fake_model_access(api) | {"CLAUDE_CODE_MAX_RETRIES": retries}
        answers = ledger.path.with_name("answers.jsonl")
        answer = Trial(ledger, answers, access, one_row).measure(QUESTION)

    assert answer.outcome == outcome
    assert ledger.spent() == {PURPOSE: 1.0}


@pytest.mark.parametrize("events", [0, 1, 4])
def test_reply_cut_short_leaves_the_whole_reservation_as_spent(
    ledger: Ledger,
    events: int,
) -> None:
    answer = measure(ledger, [Reply(output_tokens=100, events_before_drop=events)])

    assert answer.outcome == "success"
    assert ledger.spent() == {PURPOSE: 1.0}


def test_shown_result_with_line_breaks_and_note_stays_within_the_limit() -> None:
    shown = Table(("name",), [("x" * 99,)] * 50).shown()

    assert len(shown.text) <= TEXT_LIMIT
    assert shown.cut
    assert shown.text.splitlines()[1:] == [
        *["x" * 99] * shown.rows,
        f"Cut after {shown.rows} rows. There are more.",
    ]


def test_interrupt_leaves_the_whole_reservation_as_spent(
    ledger: Ledger,
    request: pytest.FixtureRequest,
) -> None:
    assert sys.platform != "win32"
    earlier = signal.signal(signal.SIGINT, signal.default_int_handler)
    request.addfinalizer(partial(signal.signal, signal.SIGINT, earlier))
    main_thread = threading.get_ident()

    def interrupt() -> None:
        signal.pthread_kill(main_thread, signal.SIGINT)
        time.sleep(30)

    with pytest.raises(KeyboardInterrupt):
        measure(ledger, [Reply(wait=interrupt)])

    assert ledger.spent() == {PURPOSE: 1.0}


def test_refused_key_stops_the_trial_and_is_written_nowhere(
    ledger: Ledger,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers = ledger.path.with_name("answers.jsonl")
    with serve_fake_model([], accepts_key=False) as api:
        trial = Trial(ledger, answers, fake_model_access(api), one_row)
        with pytest.raises(SystemExit) as stop:
            run_trial(trial, QUESTIONS)

    written = answers.read_text() + ledger.path.read_text() + capsys.readouterr().out
    assert "error_from_model_api_401" in written
    assert FAKE_KEY not in written + str(stop.value)
    assert ledger.spent() == {PURPOSE: 0}


@pytest.mark.parametrize(
    ("purpose", "usd"),
    [(PURPOSE, TRIAL_LIMIT_USD - 0.99), ("other", PROJECT_LIMIT_USD - 0.99)],
)
def test_question_without_room_never_reaches_the_model(
    ledger: Ledger,
    purpose: str,
    usd: float,
) -> None:
    Ledger(ledger.path, purpose, PROJECT_LIMIT_USD).reserve("earlier", usd)

    with serve_fake_model([]) as api:
        trial = Trial(
            ledger,
            ledger.path.with_name("answers.jsonl"),
            fake_model_access(api),
        )
        with pytest.raises(NoRoomError):
            trial.measure(QUESTION)

    assert api.model_requests == []
    assert sum(ledger.spent().values()) == usd


def test_question_with_a_result_is_not_paid_for_again(ledger: Ledger) -> None:
    measure(ledger, [])
    spent = ledger.spent()

    with serve_fake_model([]) as api:
        answers = ledger.path.with_name("answers.jsonl")
        run_trial(Trial(ledger, answers, fake_model_access(api)), (QUESTION,))

    assert api.model_requests == []
    assert ledger.spent() == spent


def test_a_cost_that_cannot_be_listed_stops_the_trial(ledger: Ledger) -> None:
    ledger.path.write_text("\n" * 100_000)
    answers = ledger.path.with_name("answers.jsonl")

    with full_disk() as leave_room:
        replies = [Reply(wait=partial(leave_room, ledger.path, 20))]
        with serve_fake_model(replies) as api:
            trial = Trial(ledger, answers, fake_model_access(api), one_row)
            with pytest.raises(SystemExit) as stop:
                run_trial(trial, QUESTIONS)

    assert "is not in the list, so $1.00 stays reserved" in str(stop.value)
    assert len(api.model_requests) == 1
    assert [entry["answer"] for entry in read_answers(answers)] == [FINAL_TEXT]
    assert ledger.spent() == {PURPOSE: 1.0}


def test_an_answer_that_cannot_be_saved_is_not_lost(ledger: Ledger) -> None:
    answers = ledger.path.with_name("answers.jsonl")
    earlier = {"question": "earlier", "outcome": "success", "answer": "x" * 9000}
    answers.write_text(f"{json.dumps(earlier)}\n")
    before = answers.read_bytes()

    with full_disk() as leave_room:
        replies = [Reply(wait=partial(leave_room, answers, 20))]
        with serve_fake_model(replies) as api:
            trial = Trial(ledger, answers, fake_model_access(api), one_row)
            with pytest.raises(SystemExit) as stop:
                run_trial(trial, QUESTIONS)

    assert len(api.model_requests) == 1
    assert json.loads(str(stop.value).splitlines()[-1])["answer"] == FINAL_TEXT
    assert answers.read_bytes() == before
    with serve_fake_model([]) as api:
        run_trial(replace(trial, access=fake_model_access(api)), (QUESTION,))
    assert [entry["question"] for entry in read_answers(answers)] == [
        "earlier",
        QUESTION.name,
    ]


def test_a_new_folder_starts_without_the_recorded_runs(tmp_path: Path) -> None:
    with serve_fake_model([]) as api:
        trial = trial_in(tmp_path / "own-runs", fake_model_access(api))
        run_trial(replace(trial, run_sql=one_row), (QUESTION,))

    entries = trial.ledger.entries()
    assert len(api.model_requests) == 1
    assert {entry.case for entry in entries} == {QUESTION.name}
