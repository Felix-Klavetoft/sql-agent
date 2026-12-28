import re
from calendar import month_abbr, month_name
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from itertools import chain, product
from types import MappingProxyType
from typing import NamedTuple
lazy from collections.abc import Callable, Iterator, Sequence

from evaluation.questions import Unit
lazy from evaluation.questions import WithAnswer
lazy from sql_agent.query_runner import Result

COUNTS = (Unit.CUSTOMERS, Unit.ORDERS, Unit.UNITS, Unit.PLACE)
PERIODS = (Unit.LAST_DAY, Unit.MONTH, Unit.QUARTER)
FURTHEST_APART = MappingProxyType(
    {
        **dict.fromkeys(COUNTS, Decimal(0)),
        Unit.EUROS: Decimal("0.50"),
        Unit.PERCENT: Decimal("0.05"),
        Unit.RATE: Decimal("0.00005"),
    },
)
COUNTRIES = MappingProxyType(
    {
        "DE": "Germany",
        "DK": "Denmark",
        "FI": "Finland",
        "NO": "Norway",
        "SE": "Sweden",
    },
)
NOT_KNOWN = re.compile(
    r"\b(?:unknown|none|missing|empty|blank|unspecified|"
    r"not (?:known|set|given|registered|recorded|specified|filled in)|"
    r"(?:no|without(?: an?)?)(?: \w+)? segment)\b",
    re.IGNORECASE,
)
MIDNIGHT = re.compile(r" 00:00:00(?:\+00)?$")

type Cell = str | None
type Cells = tuple[Cell, ...]


class Match(StrEnum):
    SAME = "the right rows"
    MORE_ROWS = "the right rows and others"
    DIFFERENT = "other rows"


class Table(NamedTuple):
    units: tuple[Unit, ...]
    rows: tuple[Cells, ...]
    order: Cells = ()
    is_wide: bool = False


def number(text: str) -> Decimal | None:
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def is_close(unit: Unit, right: Decimal, given: Decimal) -> bool:
    return abs(right - given) <= FURTHEST_APART[unit]


def ways_to_write(unit: Unit, value: str) -> set[str]:
    if unit is Unit.COUNTRY:
        return {value, COUNTRIES[value]}
    if unit not in PERIODS:
        return {value}
    year, month = value[:4], int(value[5:7])
    if unit is not Unit.MONTH:
        part = (month + 2) // 3
        name = f"Q{part}"
        names = {name, f"{year} {name}", f"{year}-{name}", f"{year}{name}"}
        start = f"{year}-{3 * part - 2:02}-01"
        numbers = {str(part), f"{year}-{part}"}
        return {value, start, f"{name} {year}", *numbers, *names}
    names = {month_name[month], month_abbr[month]}
    with_year = {f"{name} {year}" for name in names}
    return {value, value[:7], str(month), f"{month:02}", *names, *with_year}


def is_same(unit: Unit, right: Cell, given: Cell) -> bool:
    if right is None:
        return given is None or NOT_KNOWN.search(given) is not None
    if given is None:
        return False
    if unit not in FURTHEST_APART:
        return MIDNIGHT.sub("", given).strip() in ways_to_write(unit, right)
    values = number(right), number(given)
    if values[0] is None or values[1] is None:
        return False
    if is_close(unit, values[0], values[1]):
        return True
    return unit is Unit.PERCENT and is_close(unit, values[0], values[1] * 100)


def paired(
    right: Sequence[Cells],
    given: Sequence[Cells],
    is_pair: Callable[[Cells, Cells], bool],
) -> list[int] | None:
    owner: dict[int, int] = {}

    def find_place(row: int, tried: set[int]) -> bool:
        for place, cells in enumerate(given):
            if place in tried or not is_pair(right[row], cells):
                continue
            tried.add(place)
            if place not in owner or find_place(owner[place], tried):
                owner[place] = row
                return True
        return False

    if all(find_place(row, set()) for row in range(len(right))):
        return [owner[place] for place in sorted(owner)]
    return None


def tables(question: WithAnswer, correct: Result) -> Iterator[Table]:
    names = [column.name for column in correct.columns]
    order: Cells = ()
    if question.ordered_by:
        order = tuple(row[names.index(question.ordered_by)] for row in correct.rows)
    for needed in question.needed:
        places = [names.index(name) for name in needed]
        units = tuple(question.columns[name] for name in needed)
        rows = tuple(tuple(row[place] for place in places) for row in correct.rows)
        yield Table(units, rows, order)
        if len(rows) == 1 and len(units) > 1 and len(set(units)) == 1:
            yield Table(units[:1], tuple((cell,) for cell in chain(*rows)))
        if len(rows) > 1 and question.columns[needed[0]] in PERIODS:
            in_time = sorted(rows, key=str)
            for at in range(1, len(units)):
                wide = tuple(row[at] for row in in_time)
                yield Table(units[at : at + 1] * len(rows), (wide,), is_wide=True)


def match_table(table: Table, given: Result) -> Match:
    def is_pair(right: Cells, cells: Cells) -> bool:
        return all(map(is_same, table.units, right, cells, strict=True))

    choices = [
        [
            place
            for place in range(len(given.columns))
            if all(
                any(is_same(unit, right[at], row[place]) for row in given.rows)
                for right in table.rows
            )
        ]
        for at, unit in enumerate(table.units)
    ]
    best = Match.DIFFERENT
    for places in product(*choices):
        if len(set(places)) < len(places):
            continue
        if table.is_wide and list(places) != sorted(places):
            continue
        rows = [tuple(row[place] for place in places) for row in given.rows]
        in_order = paired(table.rows, rows, is_pair)
        if in_order is None:
            continue
        if table.order and tuple(table.order[row] for row in in_order) != table.order:
            continue
        if len(rows) == len(table.rows):
            return Match.SAME
        best = Match.MORE_ROWS
    return best


def compare(question: WithAnswer, correct: Result, given: Result) -> Match:
    if given.cut:
        return Match.DIFFERENT
    found = {match_table(table, given) for table in tables(question, correct)}
    return next(match for match in Match if match in found)
