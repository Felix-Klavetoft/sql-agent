import re
from decimal import Decimal
from fractions import Fraction
from itertools import chain, takewhile
from math import floor
from types import MappingProxyType
from typing import NamedTuple
lazy from collections.abc import Callable, Iterable, Iterator, Sequence

from sql_agent.column_origins import Measure, OneRow, Origin, column_origins
from sql_agent.loose_numbers import (
    NOTHING_KNOWN,
    is_money_or_percent,
    loose_numbers,
)
from sql_agent.markup import with_round_brackets
from sql_agent.overflow import overflow_in
from sql_agent.periods import (
    AMOUNT,
    OTHER_PLACE,
    PARTS,
    PERIOD_PLACE,
    added,
    is_unclear,
    mentions,
    of_date,
    of_number,
    of_text,
    other_period,
)
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column
from sql_agent.question_tools import result_of, rows_that_fit
lazy from sql_agent.loose_numbers import Known
lazy from sql_agent.overflow import Overflow
lazy from sql_agent.periods import Period, Periods
lazy from sql_agent.query_runner import Result, Row
lazy from sql_agent.question_tools import Attempt

HOW_TO_POINT = """\
Never write a value from the database yourself. Write a place, and the app puts the \
recorded value there. This holds for every text that you hand over.
- {1.3.revenue euros} is query 1, row 3, column revenue. A number needs a unit after \
the column, such as euros, customers or %. The unit can also be a text column of the \
same row, such as {1.3.amount currency}.
- {1.3.name} is a name, another text or a date. Write names as places too.
- {1.2.year} is a year, or the number of a quarter, month, week or day. It needs no \
unit.
- {1.total euros}, without a row, is a value that is the same in every row.
- {sum 1.1.revenue 1.2.revenue euros} adds values up.
- {difference 1.1.revenue 1.2.revenue euros} is the first minus the second.
- {share 1.1.revenue 1.total} is in percent. The last value is the whole, and the \
ones before it are added up.
- {change 1.1.revenue 1.2.revenue} is in percent, from the first to the second.
- Nothing is calculated from a cut result. Let SQL calculate it.
- Write the name and the period of a row before its numbers, not after them.
- The app compares the names and the period before a number with its row, and the \
currencies in a calculation. It also looks for a number without a unit and a share \
that is not between 0% and 100%. When something does not fit, you are asked once to \
check the text. Correct it, or hand it over unchanged if it is right. The user sees \
each doubt that is left.
A number outside a place is refused, in digits and in words, such as "two customers" \
or "about half". You can write years, quarters such as Q3, the first or last day of a \
month, dates from the question, the word list or your queries, and a number from the \
question with the same word after it or the same currency, also in words, such as \
"half a year"."""
PLACE = re.compile(r"\{([^{}]*)\}")
CELL = re.compile(r"(\d{1,3})\.(?:(\d{1,3})\.)?([^\s.]+)")
SIGN = re.compile(r"[-+\u2212\u2013~<>]\Z")
DASH_IN_A_WORD = re.compile(r"[a-z\d][-\u2013]\Z")
DASHES = frozenset("-\u2013")
CONTROL = re.compile(r"[\0-\x02]")
MIDNIGHT = re.compile(r" 00:00:00(?:\+00)?$")
DATES = frozenset({"date", "timestamp", "timestamptz"})
CURRENCIES = frozenset({"EUR", "SEK", "NOK", "DKK", "USD", "GBP"})
EUROS = "EUR"
TEXT_CHARACTERS = 60
UNIT_CHARACTERS = 30
SHORTEST_NAME = 3
NUMBER_CHARACTERS = 1000
YEAR_DIGITS = 4
WHOLE = 100
NO_UNIT = "no unit was given, such as euros, customers or %"

OVERFLOW = (
    "a # in it or in its row can be a number that did not fit in the pattern of to_char"
)
type ByColumn = dict[str, set[str]]


class PlaceError(Exception):
    pass


class Cell(NamedTuple):
    query: int
    row: int | None
    column: str

    def __str__(self) -> str:
        return self.described("")

    def described(self, labels: str) -> str:
        row = "every row" if self.row is None else f"row {self.row}"
        return f"query {self.query}, {row}{labels and f' ({labels})'}, {self.column}"


class Field(NamedTuple):
    column: Column
    value: str | None
    origin: Origin

    @property
    def type(self) -> str:
        return self.column.type.partition("(")[0]

    @property
    def part(self) -> str | None:
        names = self.origin.part, self.column.name
        return next((name for name in names if name in PARTS), None)

    @property
    def is_part_of_a_date(self) -> bool:
        return self.column.is_number and bool(self.date)

    @property
    def period(self) -> Period:
        return {} if self.origin.is_of_several_rows else self.date

    @property
    def written(self) -> Period:
        if not self.value or self.type != "text" or self.origin.one_row is OneRow.NAME:
            return {}
        return of_text(self.value, self.origin.part or self.part)

    @property
    def date(self) -> Period:
        if period := self.written:
            return period
        if not self.value or not self.part:
            return {}
        if self.type in DATES:
            return of_date(self.value, self.part)
        number = self.value.partition(".")[0]
        if len(number) > YEAR_DIGITS or not number.isdecimal():
            return {}
        return of_number(int(number), self.part)

    @property
    def is_name(self) -> bool:
        return self.type == "text" and not self.date

    @property
    def needs_no_mark(self) -> bool:
        text = "".join((self.value or "").split())
        if self.column.is_number or text.isdecimal():
            return False
        if self.origin.one_row is OneRow.DATE:
            is_clear = bool(self.written) and not is_unclear(self.written)
            return self.type in DATES or is_clear
        return self.origin.one_row is OneRow.NAME

    def label(self) -> str | None:
        if self.column.is_number and not self.is_part_of_a_date:
            return None
        if not self.value:
            return f"no {self.column.name}"
        is_short = len(self.value) < SHORTEST_NAME
        if self.column.is_number or self.type == "bool" or is_short:
            return f"{self.column.name} {self.value}"
        return short(self.value)


class Found(NamedTuple):
    cell: Cell
    result: Result
    field: Field
    text: str
    fields: tuple[Field, ...]
    overflow: Overflow
    in_every_row: bool = False

    @property
    def column(self) -> Column:
        return self.field.column

    def periods(self) -> Periods:
        return added(field.period for field in self.fields)

    def currency(self) -> str | None:
        codes = {field.value for field in self.fields if field.value in CURRENCIES}
        match self.field.origin.measure:
            case Measure.EUROS:
                return EUROS
            case Measure.PRICE if len(codes) == 1:
                return codes.pop()
            case _:
                return None

    def number(self) -> Fraction:
        if not self.column.is_number:
            message = f"{self.cell} is not a number"
            raise PlaceError(message)
        try:
            if len(self.text) <= NUMBER_CHARACTERS:
                return Fraction(self.text)
        except ValueError:
            pass
        message = f"{self.cell} is {short(self.text)}, which cannot be shown"
        raise PlaceError(message)

    def decimals(self) -> int:
        exponent = Decimal(self.text).as_tuple().exponent
        return max(0, -exponent) if isinstance(exponent, int) else 0

    @property
    def cited(self) -> Cell:
        return self.cell._replace(row=None) if self.in_every_row else self.cell

    def source(self) -> str:
        if self.in_every_row:
            return str(self.cited)
        others = [field for field in self.fields if field.column != self.column]
        return self.cell.described(", ".join(labels_of(others)))


class Value(NamedTuple):
    text: str
    found: tuple[Found, ...]
    is_amount: bool = True
    calculated: str = ""
    doubts: tuple[str, ...] = ()

    @property
    def is_number(self) -> bool:
        return self.is_amount or self.found[0].column.is_number

    @property
    def is_date(self) -> bool:
        field = self.found[0].field
        return not self.is_amount and (field.type in DATES or bool(field.date))

    @property
    def needs_a_mark(self) -> bool:
        first = self.found[0]
        if not self.is_amount:
            has_digit = any(character.isdigit() for character in self.text)
            return has_digit and not first.field.needs_no_mark
        return True

    def fields(self) -> tuple[Field, ...]:
        rows = [found for found in self.found if not found.in_every_row]
        return tuple(chain.from_iterable(one.fields for one in rows or self.found))

    def periods(self) -> Periods:
        rows = [found.periods() for found in self.found if not found.in_every_row]
        return rows[0] if rows and all(row == rows[0] for row in rows) else {}

    def source(self) -> str:
        if not self.calculated:
            source = self.found[0].source()
            return source[0].upper() + source[1:]
        values = "; ".join(f"{found.source()} = {found.text}" for found in self.found)
        return f"{self.calculated}: {values}"


def is_sign(text: str, before: Value | None, value: Value | None) -> bool:
    if not SIGN.search(text):
        return False
    if value and value.is_date and DASH_IN_A_WORD.search(text):
        return False
    if not before or not value or text not in DASHES:
        return True
    are_numbers = before.is_number and value.is_number
    return not (are_numbers or (before.is_date and value.is_date))


class Doubt(NamedTuple):
    place: str
    mark: int
    reason: str


class Calculation(NamedTuple):
    work: Callable[[Sequence[Fraction]], Fraction]
    description: str
    most: int | None = None
    in_percent: bool = False


def total(values: Sequence[Fraction]) -> Fraction:
    return sum(values, Fraction())


def difference(values: Sequence[Fraction]) -> Fraction:
    first, second = values
    return first - second


def share(values: Sequence[Fraction]) -> Fraction:
    *parts, whole = values
    if whole <= 0:
        message = "a share needs a whole above zero"
        raise PlaceError(message)
    return 100 * total(parts) / whole


def change(values: Sequence[Fraction]) -> Fraction:
    before, after = values
    if before <= 0:
        message = "a change in percent needs a first value above zero"
        raise PlaceError(message)
    return 100 * (after - before) / before


CALCULATIONS = MappingProxyType(
    {
        "sum": Calculation(total, "Sum"),
        "difference": Calculation(difference, "The first minus the second", most=2),
        "share": Calculation(
            share,
            "Share in percent, with the last one as the whole",
            in_percent=True,
        ),
        "change": Calculation(
            change,
            "Change in percent, from the first to the second",
            most=2,
            in_percent=True,
        ),
    },
)


def short(text: str) -> str:
    line = MIDNIGHT.sub("", " ".join(text.split()))
    if len(line) <= TEXT_CHARACTERS:
        return line
    return line[: TEXT_CHARACTERS - 1] + "…"


def labels_of(fields: Iterable[Field]) -> Iterator[str]:
    return filter(None, (field.label() for field in fields))


def fields_of(attempt: QueryRecord, result: Result, row: Row) -> tuple[Field, ...]:
    names = tuple(column.name for column in result.columns)
    origins = column_origins(attempt.sql, names)
    return tuple(map(Field, result.columns, row, origins, strict=True))


def before_unit(text: str, unit: str) -> str:
    return f"{text}{'' if unit == '%' else ' '}{unit}"


def rounded(number: Fraction, decimals: int) -> Fraction:
    steps = 10**decimals
    nearest = floor(abs(number) * steps + Fraction(1, 2))
    return Fraction(-nearest if number < 0 else nearest, steps)


def as_text(number: Fraction, decimals: int, unit: str) -> str:
    if not unit:
        return f"{rounded(number, decimals):.{decimals}f}"
    return before_unit(f"{rounded(number, decimals):,.{decimals}f}", unit)


def is_whole(result: Result) -> bool:
    return not result.cut and len(rows_that_fit(result)) == len(result.rows)


def row_for(cell: Cell, result: Result, *, in_every_row: bool) -> Row:
    shown = len(rows_that_fit(result))
    if cell.row is None:
        if not is_whole(result):
            message = f"the result of query {cell.query} is cut, so name a row"
            raise PlaceError(message)
        if not in_every_row:
            message = f"{cell.column} is not the same in every row, so name a row"
            raise PlaceError(message)
        return result.rows[0]
    if not 1 <= cell.row <= shown:
        message = f"you got {shown} rows from query {cell.query}, not a row {cell.row}"
        raise PlaceError(message)
    return result.rows[cell.row - 1]


def find(
    cell: Cell,
    attempts: Sequence[Attempt],
    *,
    row_matters: bool = False,
) -> Found:
    attempt = dict(enumerate(attempts, 1)).get(cell.query)
    result = result_of(attempt) if attempt else None
    if result is None or not isinstance(attempt, QueryRecord):
        message = f"query {cell.query} has no result"
        raise PlaceError(message)
    columns = [column.name for column in result.columns]
    if columns.count(cell.column) != 1:
        message = (
            f"query {cell.query} does not have one column {cell.column}."
            f" Its columns are {', '.join(columns)}"
        )
        raise PlaceError(message)
    if cell.row is None and len(result.rows) == 1:
        cell = cell._replace(row=1)
    at = columns.index(cell.column)
    in_every_row = (
        len(result.rows) > 1
        and not result.cut
        and len({row[at] for row in result.rows}) == 1
    )
    row = row_for(cell, result, in_every_row=in_every_row)
    text = row[at]
    if not text:
        message = f"{cell} is empty, so it has no value"
        raise PlaceError(message)
    in_every_row = in_every_row and not row_matters
    rows = [
        fields_of(attempt, result, one)
        for one in (result.rows if in_every_row else [row])
    ]
    overflow = overflow_in(attempt.sql)
    if "#" in text and cell.column in overflow.certain_in:
        message = (
            f"{cell} is {short(text)}, and PostgreSQL writes # when a number does not"
            " fit in the pattern of to_char"
        )
        raise PlaceError(message)
    fields = tuple(chain.from_iterable(rows))
    return Found(cell, result, rows[0][at], text, fields, overflow, in_every_row)


def check_unit(unit: str) -> None:
    if len(unit) > UNIT_CHARACTERS or loose_numbers(unit, NOTHING_KNOWN):
        message = "a unit is short, such as euros, customers or %, and has no number"
        raise PlaceError(message)


def unit_of(unit: str, found: tuple[Found, ...], attempts: Sequence[Attempt]) -> str:
    column = Column(name=unit, type="text")
    without = {one.cell.query for one in found if column not in one.result.columns}
    if without == {one.cell.query for one in found}:
        check_unit(unit)
        return unit
    if without:
        queries = " and ".join(f"query {query}" for query in sorted(without))
        message = f"the unit is the column {unit}, and there is none in {queries}"
        raise PlaceError(message)
    cells = [one.cell._replace(column=unit) for one in found]
    units = sorted({find(cell, attempts).text for cell in cells})
    if len(units) > 1:
        message = f"the values have different units, {' and '.join(units)}"
        raise PlaceError(message)
    return units[0]


def with_unit(
    number: Fraction,
    found: tuple[Found, ...],
    unit: str,
    attempts: Sequence[Attempt],
) -> Value:
    decimals = max(one.decimals() for one in found)
    if not unit:
        return Value(as_text(number, decimals, unit), found, doubts=(NO_UNIT,))
    return Value(as_text(number, decimals, unit_of(unit, found, attempts)), found)


def calculate(
    calculation: Calculation,
    found: tuple[Found, ...],
    unit: str,
    attempts: Sequence[Attempt],
) -> Value:
    for one in found:
        if not is_whole(one.result):
            message = (
                f"the result of query {one.cell.query} is cut, so nothing is"
                " calculated from it. Let SQL calculate it"
            )
            raise PlaceError(message)
    cells = {one.cell for one in found}
    twice = {cell for cell in cells if cell.row and cell._replace(row=None) in cells}
    if twice or len(cells) < len(found):
        message = "the same value is there twice"
        raise PlaceError(message)
    number = calculation.work([one.number() for one in found])
    if calculation.in_percent:
        value = Value(as_text(number, 1, "%"), found)
    else:
        value = with_unit(number, found, unit, attempts)
    doubts = list(value.doubts)
    if calculation.work is share and not 0 <= number <= WHOLE:
        doubts.append("the share is not between 0% and 100%")
    if len(currencies := set(filter(None, (one.currency() for one in found)))) > 1:
        names = " and ".join(sorted(currencies))
        doubts.append(f"it is calculated from amounts in {names}")
    return value._replace(calculated=calculation.description, doubts=tuple(doubts))


def value_at(place: str, attempts: Sequence[Attempt]) -> Value:
    words = place.split()
    calculation = CALCULATIONS.get(words[0]) if words else None
    if calculation:
        words = words[1:]
    cells = [
        Cell(int(cell[1]), int(cell[2]) if cell[2] else None, cell[3])
        for cell in takewhile(bool, map(CELL.fullmatch, words))
        if cell
    ]
    unit = " ".join(words[len(cells) :])
    least, most = (2, calculation.most or len(cells)) if calculation else (1, 1)
    if not least <= len(cells) <= most:
        message = "a place is written as {1.3.revenue euros} or {share 1.1.x 1.2.x}"
        raise PlaceError(message)
    columns = [(cell.query, cell.column) for cell in cells]
    found = tuple(
        find(cell, attempts, row_matters=columns.count((cell.query, cell.column)) > 1)
        for cell in cells
    )
    if calculation:
        return calculate(calculation, found, unit, attempts)
    if found[0].column.is_number:
        number = found[0].number()
        if not found[0].field.is_part_of_a_date:
            return with_unit(number, found, unit, attempts)
    value = Value(short(found[0].text), found, is_amount=False)
    is_own_name = found[0].column == Column(name=unit, type="text")
    if not unit or (is_own_name and not value.needs_a_mark):
        return value
    if is_own_name:
        check_unit(unit)
    word = unit if is_own_name else unit_of(unit, found, attempts)
    return value._replace(text=before_unit(value.text, word))


def by_column(fields: Iterable[Field]) -> ByColumn:
    texts: ByColumn = {}
    for field in fields:
        if text := field.label():
            texts.setdefault(field.column.name, set()).add(text)
    return texts


def differ(said: ByColumn, own: ByColumn) -> bool:
    return any(said[column].isdisjoint(own[column]) for column in said.keys() & own)


def all_texts(texts: ByColumn) -> set[str]:
    return set[str]().union(*texts.values())


def listed(texts: ByColumn) -> str:
    return short(", ".join(sorted(all_texts(texts))))


def not_its_row(own: ByColumn, said: str) -> str:
    row = f"it is from the row of {listed(own)}"
    return f"{row}, and the text before it says {said}"


class Said:
    def __init__(self) -> None:
        self.names: ByColumn = {}
        self.details: ByColumn = {}
        self.names_have_a_value = False

    def name(self, columns: Iterable[str], text: str) -> None:
        if self.names_have_a_value:
            self.names = {}
            self.names_have_a_value = False
        for column in columns:
            self.names.setdefault(column, set()).add(text)

    def value(self, value: Value) -> None:
        if value.is_amount:
            self.names = {}
            self.details = {}
        elif not value.found[0].field.period:
            self.details |= by_column([value.found[0].field])
        self.names_have_a_value = not value.is_amount

    def about_another_row(self, value: Value, names_in_unit: ByColumn) -> str | None:
        said = names_in_unit or self.names
        names = by_column(field for field in value.fields() if field.is_name)
        no_name_fits = all_texts(said).isdisjoint(all_texts(names))
        if differ(said, names) or (said and names and no_name_fits):
            return not_its_row(names, listed(said))
        said = self.details
        details = by_column(field for field in value.fields() if not field.is_name)
        if value.is_amount and differ(said, details):
            return not_its_row(details, listed(said))
        return None


class Placed(NamedTuple):
    place: str
    value: Value

    @property
    def period(self) -> Period:
        return {} if self.value.is_amount else self.value.found[0].field.period

    def sign(self) -> str:
        if self.value.is_amount:
            return AMOUNT
        return PERIOD_PLACE if self.period else OTHER_PLACE


class Filling:
    def __init__(self, attempts: Sequence[Attempt], known: Known) -> None:
        self.attempts = attempts
        self.known = known
        self.sources: dict[str, int] = {}
        self.cells: list[Cell] = []
        self.marked: list[tuple[Cell, ...]] = []
        self.problems: list[str] = []
        self.doubts: list[Doubt] = []
        self.columns: dict[str, set[str]] = {}
        for attempt in attempts:
            result = result_of(attempt)
            if result and isinstance(attempt, QueryRecord):
                for row in result.rows[: len(rows_that_fit(result))]:
                    self.keep_names(fields_of(attempt, result, row))
        longest_first = sorted(self.columns, key=len, reverse=True)
        self.name = re.compile(
            rf"(?<!\w)(?:{'|'.join(map(re.escape, longest_first)) or '(?!)'})(?!\w)",
        )

    def keep_names(self, fields: Iterable[Field]) -> None:
        for field in fields:
            if field.is_name and field.value and len(field.value) >= SHORTEST_NAME:
                name = short(field.value)
                self.columns.setdefault(name, set()).add(field.column.name)

    def names_in(self, text: str) -> list[str]:
        return self.name.findall(text)

    def text(self, template: str) -> str:
        parts = PLACE.split(template)
        around = "\0".join(parts[::2])
        if loose := loose_numbers(around, self.known):
            self.problems.append(f"No result has been named for {', '.join(loose)}.")
        if "{" in around or "}" in around:
            self.problems.append("A { or } stands outside a place.")
        said = Said()
        line: list[str] = []
        placed: list[Placed] = []
        values = [self.value(place) for place in parts[1::2]]
        for value in filter(None, values):
            self.cells += [found.cell for found in value.found]
        if any(map(is_sign, parts[::2], (None, *values), values, strict=False)):
            self.problems.append("A sign stands right before a place.")
        for at, part in enumerate(parts):
            if at % 2 == 0:
                for name in self.names_in(part):
                    said.name(self.columns[name], name)
                line.append(self.name.sub(OTHER_PLACE, CONTROL.sub(" ", part)))
                parts[at] = with_round_brackets(part)
            elif value := values[at // 2]:
                placed.append(Placed(part, value))
                line.append(placed[-1].sign())
                parts[at] = self.filled(placed[-1], said)
            else:
                line.append(OTHER_PLACE)
        self.compare_periods("".join(line), placed)
        return "".join(parts)

    def value(self, place: str) -> Value | None:
        try:
            return value_at(place, self.attempts)
        except PlaceError as error:
            self.problems.append(f"{{{place}}}: {error}.")
            return None

    def filled(self, placed: Placed, said: Said) -> str:
        value = placed.value
        first = value.found[0]
        if first.field.is_name:
            said.name([first.column.name], first.field.label() or "")
        else:
            self.compare(placed, said)
        is_marked = value.needs_a_mark or value.source() in self.sources
        shown = value.text + value.source() * is_marked
        self.look_for_overflow(placed.place, value, shown)
        if not value.needs_a_mark and value.source() not in self.sources:
            return with_round_brackets(value.text)
        cut = ", cut result" if any(one.result.cut for one in value.found) else ""
        return f"{with_round_brackets(value.text)} [{self.mark(value)}{cut}]"

    def mark(self, value: Value) -> int:
        source = value.source()
        if source not in self.sources:
            self.marked.append(tuple(found.cited for found in value.found))
            self.sources[source] = len(self.marked)
        return self.sources[source]

    def doubt(self, place: str, value: Value, reason: str) -> None:
        doubt = Doubt(place, self.mark(value), reason)
        if doubt not in self.doubts:
            self.doubts.append(doubt)
            self.look_for_overflow(place, value, reason)

    def look_for_overflow(self, place: str, value: Value, shown: str) -> None:
        if "#" in shown and any(one.overflow.is_possible for one in value.found):
            self.doubt(place, value, OVERFLOW)

    def compare(self, placed: Placed, said: Said) -> None:
        place, value = placed
        in_unit = {
            column: {name}
            for name in self.names_in(value.text)
            if not is_money_or_percent(name)
            for column in self.columns[name]
        }
        if row := said.about_another_row(value, in_unit):
            self.doubt(place, value, row)
        for reason in value.doubts:
            self.doubt(place, value, reason)
        said.value(value)

    def compare_periods(self, line: str, placed: Sequence[Placed]) -> None:
        periods = [(one.value.text, one.period) for one in placed if one.period]
        said = mentions(line, periods)
        amounts = [one for one in placed if one.value.is_amount]
        places = [at for at, character in enumerate(line) if character == AMOUNT]
        for at, (place, value) in zip(places, amounts, strict=True):
            if other := other_period(line, at, said, value.periods()):
                own = by_column(field for field in value.fields() if field.period)
                unclear = by_column(f for f in value.fields() if is_unclear(f.period))
                reason = not_its_row(own, other)
                if unclear:
                    reason += (
                        f". The query does not say if {listed(unclear)} is a month"
                    )
                self.doubt(place, value, reason)
