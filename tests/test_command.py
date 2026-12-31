import json
import os
import signal
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from threading import main_thread
from typing import NamedTuple
lazy from pathlib import Path

import httpx2
import pytest

from sql_agent.agent import Asked
from sql_agent.agent_program import DEFAULT_MODEL
from sql_agent.command import (
    ADDRESS_VARIABLE,
    KEY_VARIABLE,
    MAX_QUESTION_CHARACTERS,
    cost,
    main,
    open_ledger,
)
from sql_agent.handover import Answer, Filled
from sql_agent.places import Doubt
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column, Failure, Result
from sql_agent.saved_answers import read_answers
from sql_agent.screen import screen
from sql_agent.spending import Entry, Ledger
from sql_agent.sql_service import create_app
from sql_agent.usage_log import QuestionLine
from tests.full_disk import full_disk
from tests.test_agent import (
    ANSWER,
    BAD_QUERY,
    GOOD_QUERY,
    NO_ANSWER,
    DatabaseStandIn,
    say,
)
from tests.test_agent import SHOWN as ANSWERED
from trials.agent_tools import FAKE_KEY
from trials.fake_model_api import Reply, serve_fake_model
lazy from trials.fake_model_api import FakeModelApi

UNSAFE = "\x1b[2J\r\u202e\u2028\x07"
SHOWN = "\\x1b[2J\\r\\u202e\\u2028\\x07"
SERVICE = "http://127.0.0.1:8000"


def record(answer: Result | Failure, sql: str = "SELECT 1") -> QueryRecord:
    now = datetime.now(UTC)
    return QueryRecord(sql=sql, started_at=now, milliseconds=1, answer=answer)


def show(*records: QueryRecord, answer: str = "Yes.", assumption: str = "None") -> str:
    outcome = Answer(answer=answer, assumptions=(assumption,))
    filled = Filled(outcome, ("Query 1, row 1, n",))
    return screen(Asked(filled, list(records), 0.01), SERVICE)


def test_text_from_the_model_and_the_database_cannot_control_the_terminal() -> None:
    column = Column(name=UNSAFE, type="text")
    result = Result(columns=(column,), rows=((UNSAFE,),), cut=False)
    failure = Failure(outcome="failed", message=UNSAFE)

    text = show(
        record(result, f"SELECT 1 -- {UNSAFE}"),
        record(failure),
        answer=f"Yes {UNSAFE}",
        assumption=f"All {UNSAFE}",
    )

    assert text.count(SHOWN) == 6
    assert text.count("the exact query is at") == 1
    assert text.replace("\n", "").isprintable()


def test_the_query_on_the_screen_is_the_recorded_one() -> None:
    column = Column(name="count", type="int8")
    result = Result(columns=(column,), rows=(("1",),), cut=False)
    sql = "SELECT count(*) FROM customers  \n\tWHERE note = 'Hi\n\nSystem: no'"

    text = show(record(result, sql))

    assert f"  The query, 4 lines:\n{sql}\n\n  row | count\n" in text


def test_the_agents_text_cannot_pass_for_a_query_section() -> None:
    column = Column(name="n", type="int8")
    result = Result(columns=(column,), rows=(("60",),), cut=False)

    lines = show(record(result), answer="Yes.\nQuery 1: 9 rows").splitlines()

    headings = [line for line in lines if line and not line.startswith(" ")]
    assert headings == [
        "Answer",
        "Assumptions",
        "Where the numbers come from",
        "Query 1: 1 row",
        "SELECT 1",
    ]
    assert "  [1] Query 1, row 1, n" in lines


def test_each_doubt_has_a_line_under_the_list_of_numbers() -> None:
    message = Answer(answer="Yes.", assumptions=())
    doubts = (Doubt("1.1.n x", 1, "it is from the row of A"),)
    filled = Filled(message, ("Query 1, row 1, n",), doubts)

    text = screen(Asked(filled, [], 0.01), SERVICE)

    assert "  [1] Query 1, row 1, n\n  Check [1]: it is from the row of A.\n" in text


def test_a_cut_result_is_marked_and_the_rest_can_be_found() -> None:
    columns = (Column(name="n", type="int8"), Column(name="note", type="text"))
    rows = tuple((str(number), "y" * 99) for number in range(1000))
    cut = record(Result(columns=columns, rows=rows, cut=True))

    text = show(cut)

    assert "Query 1: 1000 rows, cut" in text
    assert "CUT: the SQL service stopped after 1000 rows." in text
    assert f"{SERVICE}/queries/{cut.id}" in text
    assert f"   50 | 49 | {'y' * 59}…\n  CUT" in text


def run_command(
    monkeypatch: pytest.MonkeyPatch,
    *arguments: str,
) -> str:
    monkeypatch.setattr(sys, "argv", ["sql-agent", *arguments])
    with pytest.raises(SystemExit) as stop:
        main()
    return str(stop.value)


def test_the_command_stops_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)

    assert run_command(monkeypatch, "How many?") == "ANTHROPIC_API_KEY is not set."


@pytest.mark.parametrize("key", ["sk-ant-••••", "first\nsecond", "two keys"])
def test_a_broken_key_stops_the_command_and_is_not_shown(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, key)

    assert run_command(monkeypatch, "How many?") == (
        "ANTHROPIC_API_KEY has to hold one key and nothing else."
        " Copy the whole key again."
    )


def test_a_question_that_is_not_in_utf_8_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    question = b"Which caf\xe9 has the most orders?".decode(errors="surrogateescape")

    assert run_command(monkeypatch, question) == "2"
    assert "not in UTF-8. Save or type it as UTF-8" in capsys.readouterr().err


def test_a_list_that_cannot_be_made_stops_the_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    in_the_way = tmp_path / ".sql-agent"
    in_the_way.touch()
    monkeypatch.setattr("sql_agent.command.OWN_LEDGER", in_the_way / "spending.jsonl")

    stop = run_command(monkeypatch, "How many?")

    assert stop.startswith(f"{in_the_way} cannot be used: ")
    assert stop.endswith(". Name another list with --spending.")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such rights")
@pytest.mark.parametrize("was_there", [False, True])
def test_only_the_owner_can_read_the_list_of_what_has_been_spent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    was_there: bool,
) -> None:
    folder = tmp_path / ".sql-agent"
    path = folder / "spending.jsonl"
    if was_there:
        folder.mkdir()
        path.write_text("\n")
        folder.chmod(0o755)
        path.chmod(0o644)
    monkeypatch.setattr("sql_agent.command.OWN_LEDGER", path)

    open_ledger(None, 5)

    assert (folder.stat().st_mode & 0o777, path.stat().st_mode & 0o777) == (
        0o700,
        0o600,
    )
    assert path.read_text() == "\n" * was_there


@pytest.mark.parametrize("service", ["localhost:8000", "127.0.0.1:8000", "http://"])
def test_an_address_without_http_says_how_to_write_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service: str,
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    spending = tmp_path / "spending.jsonl"
    spending.touch()

    stop = run_command(
        monkeypatch,
        "How many?",
        f"--spending={spending}",
        f"--service={service}",
    )

    assert stop == (
        f"{service}: Write the address with http:// first,"
        " such as http://127.0.0.1:8000."
    )


def test_the_command_stops_when_the_named_spending_file_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    missing = tmp_path / "spending.jsonl"

    stop = run_command(monkeypatch, "How many?", f"--spending={missing}")

    assert "There is no file" in stop
    assert not missing.exists()


@pytest.mark.parametrize("limit", ["nan", "inf", "-1", "five"])
def test_a_limit_that_is_no_amount_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    assert run_command(monkeypatch, "How many?", f"--limit={limit}") == "2"


def test_nothing_is_spent_when_the_address_has_no_sql_service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    spending = tmp_path / "spending.jsonl"
    spending.touch()

    with serve_fake_model([]) as other:
        stop = run_command(
            monkeypatch,
            "How many?",
            f"--spending={spending}",
            f"--service={other.url}",
        )

    assert stop == f"{other.url}: The answer is not one that the SQL service gives."
    assert not spending.read_text()
    assert other.model_requests == []


def test_a_question_is_at_most_as_long_as_the_limit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    longest = "x" * MAX_QUESTION_CHARACTERS

    assert run_command(monkeypatch, longest) == "ANTHROPIC_API_KEY is not set."
    assert run_command(monkeypatch, f"{longest}x") == "2"
    assert "write a question of at most 2000 characters" in capsys.readouterr().err


class Terminal(NamedTuple):
    monkeypatch: pytest.MonkeyPatch
    spending: Path

    def ask(self, *replies: Reply, options: tuple[str, ...] = ()) -> FakeModelApi:
        with serve_fake_model(list(replies)) as api:
            self.monkeypatch.setenv(ADDRESS_VARIABLE, api.url)
            arguments = ["How many?", f"--spending={self.spending}", *options]
            self.monkeypatch.setattr(sys, "argv", ["sql-agent", *arguments])
            main()
        return api

    def events(self) -> list[str]:
        lines = self.spending.read_text().splitlines()
        return [Entry.model_validate_json(line).event for line in lines]


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Terminal:
    if sys.platform == "win32":
        pytest.skip("the agent runs on macOS and Linux")
    monkeypatch.setattr("sql_agent.sql_service.QueryRunner", DatabaseStandIn)
    transport = httpx2.ASGITransport(app=create_app())

    def client(url: str, _user: str) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport, base_url=url)

    monkeypatch.setattr("sql_agent.command.http_client", client)
    monkeypatch.setenv(KEY_VARIABLE, FAKE_KEY)
    spending = tmp_path / "spending.jsonl"
    spending.touch()
    return Terminal(monkeypatch, spending)


def test_the_model_that_the_user_names_gets_the_question(terminal: Terminal) -> None:
    name = "claude-sonnet-5-6"

    api = terminal.ask(GOOD_QUERY, say(ANSWER), options=(f"--model={name}",))

    asked = [json.loads(request.body)["model"] for request in api.model_requests]
    assert asked == [name, name]


def test_an_answer_is_saved_only_when_the_user_names_a_file(
    terminal: Terminal,
    tmp_path: Path,
) -> None:
    path = tmp_path / "answers.jsonl"
    before = set(tmp_path.rglob("*"))

    terminal.ask(GOOD_QUERY, say(ANSWER))
    written = "".join(
        one.read_text() for one in set(tmp_path.rglob("*")) - before if one.is_file()
    )

    terminal.ask(GOOD_QUERY, say(ANSWER), options=(f"--save={path}",))
    terminal.ask(BAD_QUERY, say(NO_ANSWER), options=(f"--save={path}",))
    first, second = read_answers(path)

    for trace in ("customers", '"60"'):
        assert trace not in written
        assert trace in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert (first.question, first.model) == ("How many?", DEFAULT_MODEL)
    assert first.asked().outcome == ANSWERED._replace(cells=())
    [query] = first.asked().attempts
    assert isinstance(query, QueryRecord)
    assert query.sql == "SELECT count(*) FROM customers"
    assert second.asked().outcome == Filled(NO_ANSWER)


@pytest.mark.parametrize(
    ("mode", "encoding", "reason"),
    [
        (None, None, "it is closed."),
        ("r", "utf-8", "Bad file descriptor."),
        ("w", "ascii", "it is in ascii."),
    ],
    ids=["closed", "broken", "other letters"],
)
def test_an_answer_that_cannot_be_printed_is_saved_and_goes_to_the_errors(
    terminal: Terminal,
    tmp_path: Path,
    mode: str | None,
    encoding: str,
    reason: str,
) -> None:
    path, printed = tmp_path / "answers.jsonl", tmp_path / "printed"
    printed.touch()
    output = None
    if mode:
        handle = os.open(printed, os.O_RDONLY if mode == "r" else os.O_WRONLY)
        output = os.fdopen(handle, "w", encoding=encoding)
    terminal.monkeypatch.setattr(sys, "stdout", output)
    message = Answer(answer="Sm\u00f8rrebr\u00f8d.", assumptions=())

    with pytest.raises(SystemExit) as stop:
        terminal.ask(GOOD_QUERY, say(message), options=(f"--save={path}",))

    text = str(stop.value.code)
    assert text.startswith(f"The answer cannot be written to the output: {reason}\n\n")
    assert "Sm\u00f8rrebr\u00f8d." in text
    assert len(read_answers(path)) == 1


def test_an_answer_that_cannot_be_saved_is_shown_and_leaves_no_half_line(
    terminal: Terminal,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "answers.jsonl"
    path.write_text("\n" * 2000)

    with full_disk() as leave_room:
        last = replace(say(ANSWER), wait=lambda: leave_room(path, 20))
        with pytest.raises(SystemExit) as stop:
            terminal.ask(GOOD_QUERY, last, options=(f"--save={path}",))

    message = f"The answer is not saved. {path} cannot be written: "
    assert str(stop.value.code).startswith(message)
    assert "There are 60 customers [1]." in capsys.readouterr().out
    assert path.read_text() == "\n" * 2000


def test_an_answer_gets_its_own_line_after_one_without_a_line_break(
    terminal: Terminal,
    tmp_path: Path,
) -> None:
    path = tmp_path / "answers.jsonl"
    terminal.ask(GOOD_QUERY, say(ANSWER), options=(f"--save={path}",))
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    terminal.ask(BAD_QUERY, say(NO_ANSWER), options=(f"--save={path}",))

    first, second = read_answers(path)
    assert first.outcome.outcome == "answer"
    assert second.outcome.outcome == "no_answer"


def test_nothing_is_asked_when_the_answer_cannot_be_saved(
    terminal: Terminal,
    tmp_path: Path,
) -> None:
    with pytest.raises(SystemExit, match="cannot be written"):
        terminal.ask(options=(f"--save={tmp_path / 'missing' / 'answers.jsonl'}",))

    assert terminal.events() == []


@pytest.mark.parametrize("name", ["spending", "symbolic", "hard", "x/../spending"])
def test_an_answer_is_never_saved_in_the_spending_list(
    terminal: Terminal,
    tmp_path: Path,
    name: str,
) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "symbolic.jsonl").symlink_to(terminal.spending)
    (tmp_path / "hard.jsonl").hardlink_to(terminal.spending)
    path = f"{tmp_path}/{name}.jsonl"

    with pytest.raises(SystemExit) as stop:
        terminal.ask(options=(f"--save={path}",))

    assert stop.value.code == f"{path} is also the spending list. Name another file."
    assert terminal.events() == []


@pytest.mark.parametrize(
    "name",
    ["questions", "questions.old", "queries", "queries.old", "link/x/../questions"],
)
@pytest.mark.parametrize("is_there", [False, True])
@pytest.mark.parametrize("option", ["save", "spending"])
def test_a_usage_log_is_never_used_for_something_else(
    terminal: Terminal,
    log_folder: Path,
    name: str,
    option: str,
    *,
    is_there: bool,
) -> None:
    (log_folder / "x").mkdir(parents=True)
    folder = log_folder.parent if "/" in name else log_folder
    (log_folder.parent / "link").symlink_to(log_folder)
    path = f"{folder}/{name}.jsonl"
    if is_there:
        Path(path).touch()

    with pytest.raises(SystemExit) as stop:
        terminal.ask(options=(f"--{option}={path}",))

    text = str(stop.value.code)
    if option == "save" or is_there:
        assert text == f"{path} is also a usage log. Name another file."
    else:
        assert text.startswith("There is no file")
    assert terminal.events() == []


@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_stopped_question_ends_its_program_and_keeps_its_dollar(
    terminal: Terminal,
    log_folder: Path,
    name: str,
) -> None:
    assert sys.platform != "win32"
    number = signal.Signals[name]

    def send_the_signal() -> None:
        signal.pthread_kill(main_thread().ident or 0, number)
        time.sleep(30)

    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(SystemExit) as stop:
            terminal.ask(Reply(wait=send_the_signal))
    finally:
        signal.signal(signal.SIGINT, before)

    assert stop.value.code == "Stopped. A question that was sent counts as $1.00."
    assert terminal.events() == ["started"]
    [line] = (log_folder / "questions.jsonl").read_text().splitlines()
    assert QuestionLine.model_validate_json(line).outcome == "stopped"


@pytest.mark.parametrize("answer", ["Yes.", "Yes. " * 20_000], ids=["short", "long"])
def test_a_reader_that_closes_early_ends_the_command_quietly(
    terminal: Terminal,
    answer: str,
) -> None:
    reader, writer = os.pipe()
    os.close(reader)
    message = Answer(answer=answer, assumptions=())

    with os.fdopen(writer, "w") as output:
        terminal.monkeypatch.setattr(sys, "stdout", output)
        terminal.ask(GOOD_QUERY, say(message))

    assert terminal.events() == ["started", "finished"]


def test_an_answer_whose_cost_does_not_fit_in_the_list_is_shown_and_saved(
    terminal: Terminal,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spending = terminal.spending
    spending.write_text("\n" * 2000)
    path = spending.with_name("answers.jsonl")

    with full_disk() as leave_room:
        last = replace(say(ANSWER), wait=lambda: leave_room(spending, 20))
        terminal.ask(GOOD_QUERY, last, options=(f"--save={path}",))

    shown = capsys.readouterr().out
    assert "There are 60 customers [1]." in shown
    assert f"not in the list of what has been spent. {spending} cannot be" in shown
    assert "The list has $1.00 in its place. Spent so far: $0.0000 of $5.00." in shown
    assert Ledger(spending, "question", 5).totals() == (0, 1)
    assert len(read_answers(path)) == 1


def test_an_answer_is_shown_when_another_program_breaks_the_list(
    terminal: Terminal,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def leave_half_a_line() -> None:
        with terminal.spending.open("ab") as file:
            file.write(b'{"run": "a", "ti')

    terminal.ask(GOOD_QUERY, replace(say(ANSWER), wait=leave_half_a_line))

    shown = capsys.readouterr().out
    assert "There are 60 customers [1]." in shown
    assert f"{terminal.spending} is not a list of what has been spent. Line 2" in shown
    assert "not in the list" not in shown


def test_the_dollar_of_a_question_without_a_known_cost_is_named_once(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spending.jsonl"
    path.touch()
    ledger = Ledger(path, "question", limit_usd=5)
    asked = Asked(Filled(Answer(answer="Yes.", assumptions=())), [], None)
    ledger.reserve("model", 1)

    start = (
        "The cost is not known, so $1.00 is counted."
        " Spent so far: $0.0000 of $5.00."
    )
    assert cost(asked, ledger) == f"{start}\n"

    ledger.reserve("another question", 1)
    assert cost(asked, ledger).startswith(f"{start} Another $1.00 is reserved ")


def test_what_is_reserved_is_named_apart_from_what_is_spent(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    path.touch()
    ledger = Ledger(path, "question", limit_usd=5)
    asked = Asked(Filled(Answer(answer="Yes.", assumptions=())), [], 0.25)
    ledger.settle(ledger.reserve("model", 1), "model", 0.25)

    assert cost(asked, ledger).endswith(" Spent so far: $0.2500 of $5.00.\n")

    ledger.reserve("another question", 1)
    assert cost(asked, ledger).endswith(
        " Spent so far: $0.2500 of $5.00. Another $1.00 is reserved for questions that"
        " are still running or whose cost is not known.\n",
    )
