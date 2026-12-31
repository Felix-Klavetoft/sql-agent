from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import inf
from typing import Annotated, NamedTuple
from uuid import uuid4
lazy from collections.abc import Iterable
lazy from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sql_agent.whole_lines import add_lines


class NoRoomError(Exception):
    pass


class SpendingFileError(Exception):
    pass


class Entry(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    run: str
    time: str
    purpose: str
    case: str
    event: str
    usd: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    user: str | None = None


class Totals(NamedTuple):
    spent: float
    reserved: float


class DailyLimit(NamedTuple):
    user: str
    questions: int
    usd: float


def added(amounts: Iterable[float]) -> float:
    return float(sum(Decimal(str(usd)) for usd in amounts))


@dataclass(frozen=True)
class Ledger:
    path: Path
    purpose: str
    limit_usd: float
    purpose_limit_usd: float = inf
    daily: DailyLimit | None = None

    def reserve(self, case: str, usd: float) -> str:
        self.entries()
        run = uuid4().hex
        self.write(run, case, "started", usd)
        spent = self.spent()
        total = added(spent.values())
        purpose = spent[self.purpose]
        if total > self.limit_usd or purpose > self.purpose_limit_usd:
            self.write(run, case, "refused", 0)
            reason = (
                f"No room for ${usd:.2f}: all runs together could then cost"
                f" ${total:.4f}, and the limit is ${self.limit_usd:.2f}."
            )
            if purpose > self.purpose_limit_usd:
                reason = (
                    f"No room for ${usd:.2f}: the {self.purpose} could then cost"
                    f" ${purpose:.4f}, and its limit is ${self.purpose_limit_usd:.2f}."
                )
            raise NoRoomError(reason)
        if self.daily and (reason := self.over_today(self.daily, usd)):
            self.write(run, case, "refused", 0)
            raise NoRoomError(reason)
        return run

    def over_today(self, daily: DailyLimit, usd: float) -> str | None:
        day_ago = datetime.now(UTC) - timedelta(days=1)
        since = day_ago.isoformat(timespec="seconds")
        today = [
            entry.usd
            for entry in self.last_entries()
            if entry.user == daily.user
            and entry.event != "refused"
            and entry.time > since
        ]
        if len(today) > daily.questions:
            return (
                f"The user {daily.user} has asked {len(today) - 1} questions in the"
                f" last 24 hours, and the limit for one user is {daily.questions}."
            )
        if (usd_today := added(today)) > daily.usd:
            return (
                f"No room for ${usd:.2f}: the questions of the user {daily.user} in the"
                f" last 24 hours could then cost ${usd_today:.4f}, and the limit for"
                f" one user is ${daily.usd:.2f}."
            )
        return None

    def settle(self, run: str, case: str, usd: float) -> SpendingFileError | None:
        try:
            self.write(run, case, "finished", usd)
        except SpendingFileError as error:
            return error
        return None

    def spent(self) -> dict[str, float]:
        amounts: dict[str, list[float]] = {}
        for entry in self.last_entries():
            amounts.setdefault(entry.purpose, []).append(entry.usd)
        return {purpose: added(each) for purpose, each in amounts.items()}

    def totals(self) -> Totals:
        entries = self.last_entries()
        return Totals(
            spent=added(entry.usd for entry in entries if entry.event != "started"),
            reserved=added(entry.usd for entry in entries if entry.event == "started"),
        )

    def last_entries(self) -> list[Entry]:
        return list({entry.run: entry for entry in self.entries()}.values())

    def entries(self) -> list[Entry]:
        entries: list[Entry] = []
        for number, line in enumerate(self.read().split(b"\n"), start=1):
            if not line.strip():
                continue
            try:
                entries.append(Entry.model_validate_json(line))
            except ValidationError:
                reason = (
                    f"{self.path} is not a list of what has been spent."
                    f" Line {number} is not a record of a cost. Correct that line,"
                    " or remove it to go on without its cost."
                )
                raise SpendingFileError(reason) from None
        return entries

    def read(self) -> bytes:
        try:
            return self.path.read_bytes()
        except OSError as error:
            reason = f"{self.path} cannot be read: {error.strerror}."
            raise SpendingFileError(reason) from None

    def write(self, run: str, case: str, event: str, usd: float) -> None:
        entry = Entry(
            run=run,
            time=datetime.now(UTC).isoformat(timespec="seconds"),
            purpose=self.purpose,
            case=case,
            event=event,
            usd=usd,
            user=self.daily.user if self.daily else None,
        )
        line = f"{entry.model_dump_json(exclude_none=True)}\n"
        try:
            add_lines(self.path, line.encode())
        except OSError as error:
            reason = f"{self.path} cannot be written: {error.strerror}."
            raise SpendingFileError(reason) from None
