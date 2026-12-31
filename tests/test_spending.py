import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import override
lazy from pathlib import Path

import pytest

from sql_agent.command import open_ledger
from sql_agent.spending import DailyLimit, Entry, Ledger, NoRoomError, SpendingFileError
from sql_agent.users import QUESTIONS_PER_DAY, USD_PER_DAY
from tests.full_disk import full_disk

EARLIER = (
    b'{"run": "a", "time": "2026-12-27T00:00:00+00:00", "purpose": "question",'
    b' "case": "earlier", "event": "finished", "usd": 0.5}'
)


@pytest.mark.parametrize(
    "content",
    [
        b"date,amount\n2026-12-01,10\n",
        EARLIER + b"\n" + EARLIER[:-9],
        EARLIER.replace(b"0.5", b"NaN"),
        EARLIER.replace(b"0.5", b"-9"),
        b"\xff\xfe\n",
    ],
    ids=["CSV", "half a record", "no amount", "negative", "not UTF-8"],
)
def test_a_file_that_is_no_spending_list_is_left_as_it_was(
    tmp_path: Path,
    content: bytes,
) -> None:
    path = tmp_path / "spending.jsonl"
    path.write_bytes(content)
    problem = "is not a list of what has been spent.* remove it to go on without its"

    with pytest.raises(SpendingFileError, match=problem):
        Ledger(path, "question", limit_usd=5).reserve("case", 1)

    assert path.read_bytes() == content


class SlowLedger(Ledger):
    both_have_read = Barrier(2, timeout=10)

    @override
    def write(self, run: str, case: str, event: str, usd: float) -> None:
        if event == "started":
            self.both_have_read.wait()
        super().write(run, case, event, usd)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows can put two appended lines in the same place",
)
def test_two_runs_cannot_both_take_the_last_dollar(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    path.write_bytes(EARLIER)
    ledger = SlowLedger(path, "question", limit_usd=1.5)

    def is_granted(case: str) -> bool:
        try:
            ledger.reserve(case, 1)
        except NoRoomError:
            return False
        return True

    with ThreadPoolExecutor() as pool:
        granted = list(pool.map(is_granted, ("first", "second")))

    assert sum(granted) < 2
    assert ledger.spent() == {"question": 0.5 + sum(granted)}
    assert path.read_bytes().startswith(EARLIER + b"\n")


def test_a_cost_that_does_not_fit_on_the_disk_leaves_the_dollar_and_no_half_line(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spending.jsonl"
    path.touch()
    ledger = Ledger(path, "question", limit_usd=5)
    run = ledger.reserve("model", 1)
    before = path.read_bytes()

    with full_disk() as leave_room:
        leave_room(path, 20)
        problem = ledger.settle(run, "model", 0.25)

    assert str(problem).startswith(f"{path} cannot be written: ")
    assert path.read_bytes() == before
    assert ledger.reserve("model", 1)
    assert ledger.spent() == {"question": 2}


def ledger_of(path: Path, user: str, questions: int = 2, usd: float = 2.5) -> Ledger:
    path.touch()
    return Ledger(path, "question", 100, daily=DailyLimit(user, questions, usd))


def test_a_user_at_the_daily_limit_does_not_stop_another(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    anna, bo = ledger_of(path, "anna"), ledger_of(path, "bo")
    for ledger in (anna, bo, anna):
        ledger.settle(ledger.reserve("model", 1), "model", 0.1)

    for _ in range(2):
        with pytest.raises(NoRoomError, match="anna has asked 2 questions in the last"):
            anna.reserve("model", 1)

    assert bo.reserve("model", 1)


def test_the_dollars_of_a_day_are_counted_for_each_user(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    anna = ledger_of(path, "anna", questions=9)
    anna.settle(anna.reserve("model", 1), "model", 1.6)

    with pytest.raises(NoRoomError, match=r"anna in the last 24 hours .* \$2\.6000"):
        anna.reserve("model", 1)

    assert ledger_of(path, "bo").reserve("model", 1)


@pytest.mark.parametrize(("times", "usd"), [(40, 0.1), (32, 0.125), (4, 1.0)])
@pytest.mark.parametrize("daily", [None, DailyLimit("anna", 100, 5)])
def test_the_same_total_is_let_through_in_any_parts(
    tmp_path: Path,
    times: int,
    usd: float,
    daily: DailyLimit | None,
) -> None:
    path = tmp_path / "spending.jsonl"
    path.touch()
    ledger = Ledger(path, "question", 100 if daily else 5, daily=daily)
    for _ in range(times):
        ledger.settle(ledger.reserve("model", 0), "model", usd)

    assert ledger.reserve("model", 1)
    with pytest.raises(NoRoomError, match=r"\$5\.0100, and the limit"):
        ledger.reserve("model", 0.01)


def test_a_question_from_yesterday_does_not_count_for_today(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    anna = ledger_of(path, "anna", questions=1)
    earlier = datetime.now(UTC) - timedelta(hours=24, seconds=1)
    entry = Entry(
        run="a",
        time=earlier.isoformat(timespec="seconds"),
        purpose="question",
        case="model",
        event="finished",
        usd=2.4,
        user="anna",
    )
    path.write_text(entry.model_dump_json() + "\n")

    assert anna.reserve("model", 1)


def test_the_evaluation_is_not_stopped_by_a_users_day(tmp_path: Path) -> None:
    path = tmp_path / "spending.jsonl"
    path.touch()
    evaluation = open_ledger(path, 100, "evaluation")

    for _ in range(QUESTIONS_PER_DAY + 1):
        evaluation.settle(evaluation.reserve("model", 1), "model", 0.1)

    assert evaluation.spent()["evaluation"] > USD_PER_DAY
    assert ledger_of(path, "anna").reserve("model", 1)
