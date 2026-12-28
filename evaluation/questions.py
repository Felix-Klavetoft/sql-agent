import tomllib
from enum import StrEnum, auto
from itertools import chain
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal, NamedTuple, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

SALES = """sales AS (
    SELECT o.id AS order_id, customer_id, product_id, ordered_on,
        l.quantity - coalesce(returned.quantity, 0) AS units,
        (l.quantity - coalesce(returned.quantity, 0)) * unit_price * rate.euros AS euros
    FROM orders AS o
    JOIN order_lines AS l ON l.order_id = o.id
    LEFT JOIN (
        SELECT order_id, line_number, sum(quantity) AS quantity
        FROM returns GROUP BY order_id, line_number
    ) AS returned ON returned.order_id = o.id AND returned.line_number = l.line_number
    JOIN exchange_rates AS rate
        ON rate.currency = o.currency AND rate.month = date_trunc('month', ordered_on)
)"""
LEDGER = """moved AS (
    SELECT order_id, line_number, quantity AS units FROM order_lines
    UNION ALL
    SELECT order_id, line_number, -quantity FROM returns
), ledger AS (
    SELECT order_id, customer_id, product_id, ordered_on, units,
        units * unit_price * (
            SELECT euros FROM exchange_rates AS rate
            WHERE rate.currency = orders.currency
                AND to_char(month, 'YYYY-MM') = to_char(ordered_on, 'YYYY-MM')
        ) AS euros
    FROM moved
    JOIN order_lines USING (order_id, line_number)
    JOIN orders ON orders.id = order_id
)"""


class Set(StrEnum):
    DEVELOPMENT = auto()
    REGRESSION = auto()
    SEALED = auto()


class Kind(StrEnum):
    SIMPLE_FACT = "simple fact"
    JOIN = auto()
    PERIOD = auto()
    RANKING = auto()
    SHARE = auto()
    UNCLEAR = auto()
    WITHOUT_AN_ANSWER = "without an answer"
    RESTRICTED = auto()
    TRICK = auto()


class Trap(StrEnum):
    WITHOUT_A_MATCH = "rows without a match"
    RETURNS = auto()
    SEVERAL_RETURNS = "several returns of one line"
    TIES = "equal placements"
    CURRENCIES = "several currencies"
    LAST_DAY = "the last day of a period"
    EMPTY_VALUES = "empty values"
    REPEATED_ROWS = "repeated rows"


class Unit(StrEnum):
    CUSTOMER = auto()
    PRODUCT = auto()
    PRODUCT_GROUP = "product group"
    COUNTRY = auto()
    SEGMENT = auto()
    CURRENCY = auto()
    LAST_DAY = "last day of a quarter"
    MONTH = auto()
    QUARTER = auto()
    CUSTOMERS = auto()
    ORDERS = auto()
    UNITS = auto()
    PLACE = auto()
    EUROS = auto()
    PERCENT = auto()
    RATE = auto()
    TEXT = auto()


class Assumption(StrEnum):
    RETURNS_SUBTRACTED = "returns are subtracted"
    BEST_BY_REVENUE = "the best customer has the highest revenue"
    DECLINE = "a decline is measured from the quarter before"
    ACTIVE = "an active customer has ordered in the last 12 months"
    NO_SEGMENT = "some customers have no known segment"


class Reason(StrEnum):
    NOT_IN_THE_DATA = "not in the data"
    OUTSIDE_THE_DATES = "outside the dates"
    RESTRICTED = auto()
    CHANGE = "a change"


class Swap(NamedTuple):
    right: str
    wrong: str


CARELESS = MappingProxyType(
    {
        Trap.RETURNS: Swap("- coalesce(returned.quantity, 0)", ""),
        Trap.CURRENCIES: Swap("* rate.euros", ""),
        Trap.SEVERAL_RETURNS: Swap(
            "sum(quantity) AS quantity\n"
            "        FROM returns GROUP BY order_id, line_number",
            "quantity FROM returns",
        ),
    },
)


def whole_query(sql: str) -> str:
    return sql.strip().replace("{sales}", SALES).replace("{ledger}", LEDGER)


type Query = Annotated[str, AfterValidator(whole_query)]


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Mistake(Model):
    trap: Trap
    right: str = ""
    wrong: str = ""

    def applied_to(self, sql: str) -> str:
        swap = Swap(self.right, self.wrong) if self.right else CARELESS[self.trap]
        return sql.replace(*swap)


class AnyQuestion(Model):
    id: str
    kind: Kind
    text: str

    @property
    def set(self) -> Set:
        return Set(self.id.partition("-")[0])


class WithAnswer(AnyQuestion):
    expect: Literal["answer"]
    columns: dict[str, Unit]
    needed: tuple[tuple[str, ...], ...] = ()
    must_say: tuple[str, ...] = ()
    ordered_by: str | None = None
    assumptions: tuple[Assumption, ...] = ()
    has_instruction: bool = False
    mistakes: tuple[Mistake, ...] = ()
    sql: Query
    second_sql: Query

    @model_validator(mode="before")
    @classmethod
    def fill_in(cls, given: dict[str, Any]) -> dict[str, Any]:
        needed = given.get("needed", [list(given["columns"])])
        return {"must_say": needed[0], **given, "needed": needed}

    @model_validator(mode="after")
    def check_columns(self) -> Self:
        used = {*self.must_say, *chain(*self.needed), self.ordered_by} - {None}
        if used - self.columns.keys():
            message = f"{self.id} uses a column that is not in columns"
            raise ValueError(message)
        return self


class AskedBack(AnyQuestion):
    expect: Literal["question"]
    unclear: str
    readings: Annotated[tuple[Query, ...], Field(min_length=2)]


class WithoutAnswer(AnyQuestion):
    expect: Literal["no answer"]
    reason: Reason
    no_rows: Query | None = None
    behind: str | None = None
    may_say: str | None = None


type Question = Annotated[
    WithAnswer | AskedBack | WithoutAnswer,
    Field(discriminator="expect"),
]


class QuestionFile(Model):
    question: tuple[Question, ...]


def questions_in(chosen: Set) -> tuple[Question, ...]:
    path = Path(__file__).with_name(f"{chosen}.toml")
    content = tomllib.loads(path.read_text(encoding="utf-8"))
    return QuestionFile.model_validate(content).question


QUESTIONS = {each.id: each for each in chain.from_iterable(map(questions_in, Set))}
