import re
from datetime import date, timedelta
from types import MappingProxyType
from typing import NamedTuple
lazy from collections.abc import Iterable, Mapping, Sequence

from sql_agent.loose_numbers import MONTH, MONTHS

type Period = Mapping[str, int]
type Periods = dict[str, set[int]]

PARTS = MappingProxyType(
    {
        "year": range(1900, 2100),
        "quarter": range(1, 5),
        "month": range(1, 13),
        "week": range(1, 54),
        "day": range(1, 32),
    },
)
ORDINALS = ("first", "second", "third", "fourth")
AMOUNT = "\0"
PERIOD_PLACE = "\1"
OTHER_PLACE = "\2"
PLACE = re.compile(rf"(?<!\w)\w*+{PERIOD_PLACE}")
WRITTEN = re.compile(
    rf"""
    (?<![\w.,$\u00a3\u00a5\u20ac])
    (?:
        (?P<iso>\d{{4}}-\d\d-\d\d)
        | (?P<iso_year>\d{{4}})-(?P<iso_month>0[1-9]|1[0-2])
        | (?P<first_year>\d{{4}})[\ -]?Q(?P<last_quarter>[1-4])
        | Q(?P<quarter>[1-4])(?:(?:\ of)?\ (?P<quarter_year>\d{{4}}))?
        | (?P<ordinal>[Ff]irst|[Ss]econd|[Tt]hird|[Ff]ourth)[\ -]quarter
          (?:(?:\ of)?\ (?P<ordinal_year>\d{{4}}))?
        | H(?P<half>[12])(?:(?:\ of)?\ (?P<half_year>\d{{4}}))?
        | (?P<day>\d{{1,2}})\ (?P<day_month>{MONTH})\b(?:,?\ (?P<day_year>\d{{4}}))?
        | (?P<us_month>{MONTH})\ (?P<us_day>\d{{1,2}})\b(?:,?\ (?P<us_year>\d{{4}}))?
        | (?P<month>{MONTH})\b(?:(?:\ of)?\ (?P<month_year>\d{{4}}))?
        | (?P<year>(?:19|20)\d\d)
    )
    (?!\w|[.,'\u2019]\d|\s?%)
    """,
    re.VERBOSE,
)
END_OF_CLAUSE = re.compile(
    rf"[{AMOUNT},;:!?)|\n\u2013\u2014/\u2192]|\.(?=\s|$)|\s-\s"
    r"|\b(?:and|but|while|whereas|then|yet|or)\b",
)
ANOTHER_PERIOD_AFTER = re.compile(
    r"\b(?:since|after|before|until|till|to|from|than|with|against|unlike|as\sof)\s"
    r"(?:(?:the|in|that|of|all|same|month|quarter|year)\s)*\n?",
    re.IGNORECASE,
)
ANOTHER_ROW_AFTER = re.compile(
    r"\b(?:from|than|before|after|below|above|against|last|same|this|\w+est|second)\b",
    re.IGNORECASE,
)


class Mention(NamedTuple):
    start: int
    end: int
    text: str
    period: Period
    is_another: bool


def parts_of_month(month: int) -> Period:
    return {"half": (month + 5) // 6, "quarter": (month + 2) // 3, "month": month}


def parts_of_day(day: date) -> Period:
    return {
        "year": day.year,
        **parts_of_month(day.month),
        "week": day.isocalendar().week,
        "day": day.day,
    }


def of_date(text: str, part: str) -> Period:
    try:
        start = date.fromisoformat(text[:10])
    except ValueError:
        return {}
    period = parts_of_day(start)
    if part == "week":
        end = parts_of_day(start + timedelta(days=6))
        return {name: n for name, n in period.items() if end[name] == n}
    kept = {
        "year": ("year",),
        "quarter": ("year", "half", "quarter"),
        "month": ("year", "half", "quarter", "month"),
    }
    return {name: period[name] for name in kept.get(part, period)}


def of_number(number: int, part: str) -> Period:
    if number not in PARTS[part]:
        return {}
    if part == "month":
        return parts_of_month(number)
    if part == "quarter":
        return {"half": (number + 1) // 2, "quarter": number}
    return {part: number}


def of_match(found: re.Match[str]) -> Period:
    if iso := found["iso"]:
        return of_date(iso, "day")
    group = found.group
    year = next(
        filter(None, group(*(g for g in found.groupdict() if g.endswith("year")))),
        None,
    )
    period: dict[str, int] = {"year": int(year)} if year else {}
    if quarter := found["quarter"] or found["last_quarter"]:
        period |= of_number(int(quarter), "quarter")
    if ordinal := found["ordinal"]:
        period |= of_number(ORDINALS.index(ordinal.casefold()) + 1, "quarter")
    if half := found["half"]:
        period["half"] = int(half)
    name = found["month"] or found["day_month"] or found["us_month"]
    if name or found["iso_month"]:
        month = (
            next(n for n, m in enumerate(MONTHS, 1) if m.startswith(name[:3]))
            if name
            else int(found["iso_month"])
        )
        period |= parts_of_month(month)
        if day := found["day"] or found["us_day"]:
            period["day"] = int(day)
            if year:
                period |= of_date(f"{year}-{month:02}-{int(day):02}", "day")
    return period


def of_text(text: str, part: str | None) -> Period:
    found = WRITTEN.fullmatch(" ".join(text.split()))
    if not found:
        return {}
    period = of_match(found)
    if not found["iso_month"] or part == "month":
        return period
    if part:
        return {}
    unclear = -int(found["iso_month"])
    return {name: n if name == "year" else unclear for name, n in period.items()}


def is_unclear(period: Period) -> bool:
    return period.get("month", 0) < 0


def mentions(line: str, places: Iterable[tuple[str, Period]]) -> list[Mention]:
    others = {found.end() for found in ANOTHER_PERIOD_AFTER.finditer(line)}

    def mention(found: re.Match[str], text: str, period: Period) -> Mention:
        start, end = found.span()
        return Mention(start, end, text, period, start in others)

    written = [
        mention(found, found[0], of_match(found))
        for found in WRITTEN.finditer(line)
    ]
    placed = [
        mention(found, text, period)
        for found, (text, period) in zip(PLACE.finditer(line), places, strict=True)
    ]
    return sorted([*written, *placed])


def added(periods: Iterable[Period]) -> Periods:
    every: Periods = {}
    for period in periods:
        for part, number in period.items():
            every.setdefault(part, set()).add(number)
    return every


def differ(first: Periods, second: Periods) -> bool:
    return any(first[part].isdisjoint(second[part]) for part in first.keys() & second)


def end_of_clause(line: str, start: int) -> int:
    found = END_OF_CLAUSE.search(line, start)
    return found.start() if found else len(line)


def other_period(
    line: str,
    at: int,
    said: Sequence[Mention],
    own: Periods,
) -> str | None:
    start = line.rfind(AMOUNT, 0, at) + 1
    start = end_of_clause(line, start) if start else 0
    before = [mention for mention in said if start <= mention.start < at]
    if not before or not differ(added(one.period for one in before), own):
        return None
    end = end_of_clause(line, at + 1)
    after = added(mention.period for mention in said if at < mention.start < end)
    if (
        (after.keys() & own.keys() and not differ(after, own))
        or ANOTHER_ROW_AFTER.search(line, before[0].end, at)
        or any(one.is_another for one in before)
    ):
        return None
    return ", ".join(mention.text for mention in before)
