import contextlib
import time
from datetime import UTC, datetime
lazy from collections.abc import Sequence

import pytest

from sql_agent.handover import (
    Answer,
    Filled,
    HandoverError,
    NoAnswer,
    QuestionBack,
    read_handover,
)
from sql_agent.places import Cell
from sql_agent.query_check import check_query
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column, Failure, Result
from sql_agent.question_tools import SHOWN_ROWS, QuestionTools
from sql_agent.service_client import SqlService, http_client
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_runner import Row

QUESTION = (
    "Which top 5 customers had more than 10 orders and bought for over €5000"
    " in Q3 2026?"
)
SQL = """\
SELECT 1 FROM orders
WHERE ordered_on < DATE '2026-10-16' AND ordered_on >= DATE 'July 14, 2026'"""


def record(
    columns: Sequence[tuple[str, str]],
    *rows: Row,
    cut: bool = False,
    sql: str = SQL,
) -> QueryRecord:
    result = Result(
        columns=tuple(Column(name=name, type=kind) for name, kind in columns),
        rows=rows,
        cut=cut,
    )
    return QueryRecord(
        sql=sql,
        started_at=datetime.now(UTC),
        milliseconds=1,
        answer=result,
    )


NAME = ("name", "text")
REVENUE = ("revenue", "numeric(10,2)")
CUSTOMERS = record(
    [NAME, REVENUE, ("total", "numeric"), ("orders", "int8")],
    ("Ash Bistro", "17138.40", "68977.99", "3"),
    ("Birch Bistro", "5249.87", "68977.99", "1"),
    ("Cedar Hotel", "0.00", "68977.99", None),
)
QUARTERS = record(
    [NAME, ("quarter", "timestamptz"), ("currency", "text"), ("amount", "numeric")],
    ("Ash Bistro", "2026-04-01 00:00:00+00", "SEK", "300.00"),
    ("Ash Bistro", "2026-07-01 00:00:00+00", "SEK", "200.0"),
    ("Birch Bistro", "2026-07-01 00:00:00+00", "NOK", "-1234.5"),
)
SEGMENTS = record(
    [("segment", "text"), ("month", "numeric"), ("customers", "int8")],
    ("Shop", "9", "19"),
    (None, "9", "5"),
)
CUT = record([NAME, REVENUE], ("Ash Bistro", "1.00"), ("Birch Bistro", "2"), cut=True)
LONG = record([NAME, REVENUE], *[("Ash Bistro", "1.00")] * (SHOWN_ROWS + 1))
FAILED = QueryRecord(
    sql=SQL,
    started_at=datetime.now(UTC),
    milliseconds=1,
    answer=Failure(outcome="failed", message="No."),
)
TOTAL = record([("total", "numeric")], ("68977.99",))
OTHER_NAME = record([("customer", "text"), ("orders", "int8")], ("Dune Shop", "0"))
JOINED = record([NAME, NAME, ("units", "int4")], ("Ash Bistro", "Green tea", "9"))
YEARS = record([("year", "numeric"), ("Orders", "int8")], ("2025", "7"), ("2026", "5"))
RECORDS = (
    CUSTOMERS,
    QUARTERS,
    SEGMENTS,
    CUT,
    LONG,
    FAILED,
    TOTAL,
    OTHER_NAME,
    JOINED,
    YEARS,
)


@pytest.fixture
def tools(service: SqlService) -> QuestionTools:
    return QuestionTools(service, list(RECORDS))


@pytest.fixture
def service() -> SqlService:
    return SqlService(http_client("http://sql"))


def read(handover: Handover, tools: QuestionTools) -> Filled:
    return read_handover(handover.model_dump_json(), QUESTION, tools)


def answer(text: str) -> Answer:
    return Answer(answer=text, assumptions=())


def is_shown_without_doubt(filled: Filled) -> bool:
    return bool(filled.sources) and not filled.doubts


def reasons(filled: Filled) -> list[str]:
    return [doubt.reason for doubt in filled.doubts]


@pytest.mark.parametrize(
    ("template", "text"),
    [
        (
            "{1.1.name} has {1.1.revenue euros}, {1.2.name} {1.2.revenue euros}.",
            "Ash Bistro has 17,138.40 euros [1], Birch Bistro 5,249.87 euros [2].",
        ),
        (
            "Ash Bistro has {1.1.revenue euros}.",
            "Ash Bistro has 17,138.40 euros [1].",
        ),
        (
            "The highest is {1.1.revenue euros} of {1.total euros}.",
            "The highest is 17,138.40 euros [1] of 68,977.99 euros [2].",
        ),
        (
            "{1.1.name} and {1.2.name} have {1.2.revenue euros} and more.",
            "Ash Bistro and Birch Bistro have 5,249.87 euros [1] and more.",
        ),
        (
            "{2.1.name} fell from {2.1.amount currency} to {2.2.amount currency}.",
            "Ash Bistro fell from 300.00 SEK [1] to 200.0 SEK [2].",
        ),
        (
            "1. {3.1.segment}: {3.1.customers customers}\n2. {3.2.customers customers}",
            "1. Shop: 19 customers [1]\n2. 5 customers [2]",
        ),
        (
            "{1.1.name} has {7.total euros}. The total is {7.total euros}.",
            "Ash Bistro has 68,977.99 euros [1]. The total is 68,977.99 euros [1].",
        ),
        (
            "{4.1.name} has {4.1.revenue euros}",
            "Ash Bistro has 1.00 euros [1, cut result]",
        ),
        (
            "{sum 1.1.revenue 1.2.revenue euros}",
            "22,388.27 euros [1]",
        ),
        (
            "{difference 1.2.revenue 1.1.revenue euros}",
            "-11,888.53 euros [1]",
        ),
        (
            "{share 1.1.revenue 1.2.revenue 1.total}",
            "32.5% [1]",
        ),
        (
            "{change 2.1.amount 2.2.amount}",
            "-33.3% [1]",
        ),
        (
            "{10.1.year}: {10.1.Orders orders}, {10.2.year}: {10.2.Orders orders}",
            "2025 [1]: 7 orders [2], 2026 [3]: 5 orders [4]",
        ),
        (
            "{1.2.revenue avg. euros\nper line}.",
            "5,249.87 avg. euros per line [1].",
        ),
    ],
    ids=[
        "a name and its number",
        "a name that the agent wrote itself",
        "a number without its name, and a total",
        "a number after two names",
        "the currency and the period of the row",
        "a list, with an empty segment",
        "a number that no name belongs to",
        "a value from a cut result",
        "sum",
        "difference",
        "share",
        "change",
        "a year",
        "a unit with an abbreviation and a line break",
    ],
)
def test_the_app_fills_in_the_values_of_the_rows(
    tools: QuestionTools,
    template: str,
    text: str,
) -> None:
    filled = read(answer(template), tools)

    assert filled.message == answer(text)
    assert not filled.doubts


@pytest.mark.parametrize(
    ("place", "text"),
    [
        ("{1.1.amount kronor}", "1,234.50 kronor [1]"),
        ("{1.1.amount currency}", "1,234.50 SEK [1]"),
        ("{1.1.share %}", "12.5% [1]"),
        ("{1.1.year currency}", "2026 SEK [1]"),
        ("{1.1.name customer}", "Ash Bistro customer"),
        ("{1.1.currency currency}", "SEK"),
        ("{1.1.customers customers}", "60 customers [1]"),
    ],
)
def test_a_unit_after_a_text_is_shown(
    service: SqlService,
    place: str,
    text: str,
) -> None:
    texts = ["name", "amount", "share", "currency", "customers"]
    columns = [*((name, "text") for name in texts), ("year", "numeric")]
    row = ("Ash Bistro", "1,234.50", "12.5", "SEK", "60", "2026")
    tools = QuestionTools(service, [record(columns, row)])

    assert read(answer(place), tools).message == answer(text)


@pytest.mark.parametrize(
    ("place", "first", "second", "text"),
    [
        ("share", "312.5", "1000", "31.3%"),
        ("share", "313.5", "1000", "31.4%"),
        ("share", "312.4", "1000", "31.2%"),
        ("share", "999.5", "1000", "100.0%"),
        ("change", "1000", "687.5", "-31.3%"),
        ("change", "1000", "999.5", "-0.1%"),
        ("change", "1000", "999.6", "0.0%"),
    ],
)
def test_a_percentage_is_rounded_as_postgresql_does(
    service: SqlService,
    place: str,
    first: str,
    second: str,
    text: str,
) -> None:
    columns = [("first", "numeric"), ("second", "numeric")]
    tools = QuestionTools(service, [record(columns, (first, second))])

    filled = read(answer(f"{{{place} 1.1.first 1.1.second}}"), tools)

    assert filled.message == answer(f"{text} [1]")


def test_each_number_is_followed_to_its_query_row_and_column(
    tools: QuestionTools,
) -> None:
    text = (
        "{1.1.revenue euros}, {share 1.1.revenue 1.1.total}, {1.1.revenue euros},"
        " {3.2.customers customers}, {9.1.units units}, {10.1.Orders orders}"
    )

    filled = read(answer(text), tools)

    assert filled.message == answer(
        "17,138.40 euros [1], 24.8% [2], 17,138.40 euros [1],"
        " 5 customers [3], 9 units [4], 7 orders [5]",
    )
    assert filled.sources == (
        "Query 1, row 1 (Ash Bistro), revenue",
        (
            "Share in percent, with the last one as the whole: query 1, row 1"
            " (Ash Bistro), revenue = 17138.40; query 1, every row, total = 68977.99"
        ),
        "Query 3, row 2 (no segment, month 9), customers",
        "Query 9, row 1 (Ash Bistro, Green tea), units",
        "Query 10, row 1 (year 2025), Orders",
    )


def test_a_sum_is_exact(service: SqlService) -> None:
    large = record(
        [("n", "numeric")],
        ("90071992547409930000000000000000.1",),
        ("0.2",),
    )
    tools = QuestionTools(service, [large])

    filled = read(answer("{sum 1.1.n 1.2.n euros}"), tools)

    assert filled.message == answer(
        "90,071,992,547,409,930,000,000,000,000,000.3 euros [1]",
    )


ORDERS = ("orders", "int8")
BY_YEAR = record(
    [("year", "numeric"), ORDERS],
    ("2025", "715"),
    ("2026", "529"),
)
UNITS_BY_YEAR = record(
    [("extract", "numeric"), ("units", "int8")],
    ("2026", "11429"),
    ("2025", "7947"),
    sql="SELECT extract(year FROM ordered_on), sum(quantity) AS units FROM lines",
)
BY_QUARTER = record(
    [("start", "date"), ORDERS],
    ("2026-04-01", "166"),
    ("2026-07-01", "162"),
    sql="""\
WITH q AS (SELECT date_trunc('quarter', ordered_on) AS start FROM orders)
SELECT start::date, count(*) AS orders FROM q GROUP BY 1 ORDER BY 1""",
)
BY_MONTH = record(
    [("month", "date"), ORDERS],
    ("2025-12-01", "70"),
    ("2026-07-01", "50"),
    ("2026-08-01", "58"),
)
BY_MONTH_AS_TEXT = record(
    [("ym", "text"), ORDERS],
    ("2026-06", "55"),
    sql="SELECT to_char(ordered_on, 'YYYY-MM') AS ym, count(*) AS orders FROM orders",
)
FIRST_ORDERS = record(
    [NAME, ("first_order", "date"), ORDERS],
    ("Ash Bistro", "2025-03-02", "9"),
    sql="""\
SELECT name, min(ordered_on) AS first_order, count(*) AS orders
FROM customers AS c JOIN orders ON customer_id = c.id GROUP BY 1""",
)
QUARTER_NUMBERS = record(
    [("q", "numeric"), ORDERS],
    ("2", "166"),
    ("3", "157"),
    sql="SELECT extract(quarter FROM ordered_on) AS q, count(*) AS orders FROM orders",
)
PERIODS = (
    BY_YEAR,
    UNITS_BY_YEAR,
    BY_QUARTER,
    BY_MONTH,
    BY_MONTH_AS_TEXT,
    FIRST_ORDERS,
    QUARTER_NUMBERS,
)


@pytest.mark.parametrize(
    "template",
    [
        "- July 2026: {4.2.orders orders}\n- August 2026: {4.3.orders orders}",
        "| Month | Orders |\n| July | {4.2.orders x} |\n| August | {4.3.orders x} |",
        "{1.1.year}: {2.2.units units}.\n{1.2.year}: {2.1.units units}.",
        "Orders fell from {3.1.orders orders} in Q2 to {3.2.orders orders} in Q3.",
        "Up from {1.2.orders x} in {1.2.year} to {1.1.orders x} in {1.1.year}.",
        "In Q3 2026 orders fell from {3.1.orders orders} to {3.2.orders orders}.",
        "Q3 2026 had {3.2.orders orders}, compared with {3.1.orders orders} in Q2.",
        "Since Q2 2026 orders have fallen to {3.2.orders orders}.",
        "In Q3 2026 orders fell by {change 3.1.orders 3.2.orders}.",
        "2026 had {1.2.orders x}. The best month was August, with {4.3.orders x}.",
        "2026 is behind. The year before had {1.1.orders orders}.",
        "Q2 2026 was best. The third quarter had {3.2.orders orders}.",
        "In 2025 and 2026 there were {1.1.orders x} and {1.2.orders orders}.",
        "From July to September 2026 the best month had {4.3.orders orders}.",
        "The last whole quarter before Q4 had {3.2.orders orders} in Q3 2026.",
        "In 2026, {6.1.name} had {6.1.orders orders}.",
        "It may be low, but in June it was {5.1.orders orders}.",
        "Q{7.1.q}: {7.1.orders orders}. Quarter {7.2.q}: {7.2.orders orders}.",
    ],
)
def test_a_number_beside_its_own_period_is_accepted(
    service: SqlService,
    template: str,
) -> None:
    tools = QuestionTools(service, list(PERIODS))

    assert is_shown_without_doubt(read(answer(template), tools))


@pytest.mark.parametrize(
    ("template", "row", "said"),
    [
        ("{1.1.year}: {2.1.units units}.", "extract 2026", "2025"),
        ("2025: {2.1.units units}, 2026: {2.1.units x}.", "extract 2026", "2025"),
        ("{2.1.units x} in all, 2026: {2.2.units x}.", "extract 2025", "2026"),
        ("In July 2026 there were {4.1.orders orders}.", "2025-12-01", "July 2026"),
        ("On 14 July 2026 it was {4.3.orders x}.", "2026-08-01", "14 July 2026"),
        ("Q3 2026 had {3.1.orders orders}.", "2026-04-01", "Q3 2026"),
        ("The third quarter had {3.1.orders x}.", "2026-04-01", "third quarter"),
        ("{4.2.month}: {5.1.orders orders}.", "2026-06", "2026-07-01"),
        ("{5.1.ym}: {4.2.orders orders}.", "2026-07-01", "2026-06"),
        ("2025\n- July: {4.2.orders orders}", "2026-07-01", "2025, July"),
        ("Q{7.1.q}: {7.2.orders orders}.", "q 3", "2"),
    ],
)
def test_a_number_beside_another_period_gives_a_doubt(
    service: SqlService,
    template: str,
    row: str,
    said: str,
) -> None:
    tools = QuestionTools(service, list(PERIODS))
    question = "How many orders were there in 2025, and on 14 July 2026?"

    filled = read_handover(answer(template).model_dump_json(), question, tools)

    reason = f"it is from the row of {row}, and the text before it says {said}"
    assert reason in reasons(filled)


PRICES = """\
WITH lines AS (
    SELECT o.currency, quantity * unit_price AS price, euros, o.id
    FROM orders AS o JOIN order_lines ON order_id = o.id
    JOIN exchange_rates AS e ON e.currency = o.currency
)
SELECT currency, sum(price) AS amount, sum(price * euros) AS converted,
    count(DISTINCT id) AS orders
FROM lines GROUP BY 1"""
IN_TWO_CURRENCIES = record(
    [("currency", "text"), ("amount", "numeric"), ("converted", "numeric"), ORDERS],
    ("NOK", "300.00", "30.00", "3"),
    ("SEK", "600.00", "6000.00", "6"),
    sql=PRICES,
)


@pytest.mark.parametrize("calculation", ["share", "change", "sum", "difference"])
def test_a_calculation_from_amounts_in_different_currencies_gives_a_doubt(
    service: SqlService,
    calculation: str,
) -> None:
    tools = QuestionTools(service, [IN_TWO_CURRENCIES])

    for column in ("converted", "orders"):
        text = f"{{{calculation} 1.1.{column} 1.2.{column} x}}"
        assert is_shown_without_doubt(read(answer(text), tools))
    for column, currencies in (("amount", "NOK and SEK"), ("converted", "EUR and NOK")):
        filled = read(answer(f"{{{calculation} 1.1.amount 1.2.{column} x}}"), tools)
        assert reasons(filled) == [f"it is calculated from amounts in {currencies}"]


NAMED = """\
SELECT o.currency, date_trunc('quarter', ordered_on)::date AS start,
    sum(quantity * unit_price) AS amount, sum(quantity * unit_price * euros) AS net
FROM orders AS o JOIN order_lines ON order_id = o.id
JOIN exchange_rates AS e ON e.currency = o.currency GROUP BY 1, 2"""
UNNAMED = (
    NAMED.replace(" AS start", "").replace(" AS amount", "").replace(" AS net", "")
)
QUERIES = {
    "[named]": NAMED,
    "[unnamed]": UNNAMED,
    "[list]": "(currency, start, amount, net)",
}


@pytest.mark.parametrize(
    "form",
    [
        NAMED.replace("'quarter'", "'QUARTER'"),
        "WITH t[list] AS ([unnamed]) SELECT currency, start, amount, net FROM t",
        "SELECT * FROM ([unnamed]) AS t[list]",
        "WITH t AS ([unnamed]) SELECT x.* FROM t AS x[list]",
        "[named] UNION ALL [named]",
        "WITH a AS (WITH b[list] AS ([unnamed]) SELECT * FROM b) SELECT * FROM a",
        """\
WITH a AS (SELECT currency, start, amount AS v FROM ([named]) AS x),
    b AS (SELECT currency, net AS v FROM ([named]) AS x)
SELECT a.currency, start, a.v AS amount, b.v AS net FROM a JOIN b USING (currency)""",
    ],
    ids=[
        "capitals",
        "WITH and a column list",
        "a star from a subquery and a column list",
        "a table's alias and a column list",
        "UNION",
        "WITH in WITH",
        "one name for two columns",
    ],
)
def test_a_column_is_followed_through_the_query(
    service: SqlService,
    form: str,
) -> None:
    sql = form
    for word, text in QUERIES.items():
        sql = sql.replace(word, text)
    columns = [
        ("currency", "text"),
        ("start", "date"),
        ("amount", "numeric"),
        ("net", "numeric"),
    ]
    rows = (
        ("NOK", "2026-04-01", "300.00", "30.00"),
        ("SEK", "2026-07-01", "600.00", "60.00"),
    )
    tools = QuestionTools(service, [record(columns, *rows, sql=sql)])

    right = "Q2: {1.1.net euros}. Q3: {1.2.net euros}. {sum 1.1.net 1.2.net euros}"
    assert is_shown_without_doubt(read(answer(right), tools))
    for wrong in ("Q2: {1.2.net euros}.", "{sum 1.1.amount 1.2.amount euros}"):
        assert read(answer(wrong), tools).doubts


VALUES = """\
SELECT o.currency, [value] AS value FROM orders AS o
JOIN order_lines ON order_id = o.id
JOIN exchange_rates AS e ON e.currency = o.currency GROUP BY 1"""


def read_sum_of(value: str, service: SqlService) -> Filled:
    columns = [("currency", "text"), ("value", "numeric")]
    rows = (("NOK", "300.00"), ("SEK", "600.00"))
    recorded = record(columns, *rows, sql=VALUES.replace("[value]", value))
    tools = QuestionTools(service, [recorded])
    return read(answer("{sum 1.1.value 1.2.value x}"), tools)


@pytest.mark.parametrize(
    "value",
    [
        "sum(quantity) FILTER (WHERE unit_price > 100)",
        "sum(CASE WHEN unit_price > 100 THEN quantity ELSE 0 END)",
        "sum(CASE unit_price WHEN 100 THEN quantity END)",
        "count(unit_price)",
        "rank() OVER (ORDER BY sum(unit_price))",
        "100 * max(unit_price) / sum(unit_price)",
        "sum(unit_price * euros) FILTER (WHERE unit_price > 100)",
        "sum(unit_price * coalesce(euros, 1))",
        "sum(CASE WHEN o.currency = 'EUR' THEN unit_price ELSE unit_price * euros END)",
    ],
)
def test_a_condition_on_the_price_does_not_make_an_amount(
    service: SqlService,
    value: str,
) -> None:
    assert is_shown_without_doubt(read_sum_of(value, service))


@pytest.mark.parametrize(
    "value",
    [
        "sum(unit_price) FILTER (WHERE euros IS NOT NULL)",
        "sum(CASE WHEN euros > 0 THEN unit_price ELSE 0 END)",
        "sum(sum(unit_price)) OVER (PARTITION BY o.currency ORDER BY min(euros))",
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY unit_price)",
        "nullif(greatest(sum(unit_price) / count(euros), 0), 0)",
        "(SELECT max(unit_price) FROM order_lines)",
    ],
)
def test_a_condition_on_the_rate_does_not_convert_an_amount(
    service: SqlService,
    value: str,
) -> None:
    filled = read_sum_of(value, service)

    assert reasons(filled) == ["it is calculated from amounts in NOK and SEK"]


@pytest.mark.parametrize(
    ("codes", "doubted"),
    [
        (("EUR", "NOK"), False),
        ((None, "NOK"), False),
        ((None, None), False),
        (("NOK", None), True),
    ],
)
def test_an_amount_beside_euros_gives_a_doubt_only_when_its_currency_is_known(
    service: SqlService,
    codes: tuple[str | None, str | None],
    *,
    doubted: bool,
) -> None:
    columns = [("currency", "text"), ("value", "numeric")]
    values = ("sum(unit_price)", "sum(unit_price * euros)")
    first, second = (
        record(columns, (code, "300.00"), sql=VALUES.replace("[value]", value))
        for code, value in zip(codes, values, strict=True)
    )
    tools = QuestionTools(service, [first, second])

    filled = read(answer("{sum 1.1.value 2.1.value euros}"), tools)

    amounts = ["it is calculated from amounts in EUR and NOK"]
    assert reasons(filled) == (amounts if doubted else [])


COUNT_NAMED_QUARTER = """\
SELECT count(*) AS total,
    sum(CASE WHEN ordered_on >= '2026-07-01' THEN 1 END) AS quarter
FROM orders WHERE ordered_on >= '2026-01-01' AND ordered_on < '2026-10-01'"""


def test_a_count_that_cannot_be_a_quarter_is_no_period(service: SqlService) -> None:
    columns = [("total", "int8"), ("quarter", "int8")]
    recorded = record(columns, ("504", "157"), sql=COUNT_NAMED_QUARTER)
    tools = QuestionTools(service, [recorded])

    text = "Q3 had {share 1.1.quarter 1.1.total}, or {1.1.quarter orders}."
    filled = read(answer(text), tools)

    assert filled.message == answer("Q3 had 31.2% [1], or 157 orders [2].")
    assert not filled.doubts


CALENDAR = """\
WITH c AS (SELECT DATE '2026-04-01' AS d UNION ALL SELECT DATE '2026-07-01')
SELECT [value], count(o.id) AS n FROM c LEFT JOIN orders AS o
ON ordered_on >= d AND ordered_on < d + INTERVAL '3 months' GROUP BY 1"""


@pytest.mark.parametrize(
    "value",
    [
        "extract(quarter FROM d) AS quarter",
        "date_part('QUARTER', d + 30) AS q",
        "extract(quarter FROM d - INTERVAL '1 month' + INTERVAL '1 month') AS q",
        "to_char(d, 'Q')::int AS q",
        "dense_rank() OVER (ORDER BY d) + 1 AS quarter",
        "(d - DATE '2026-01-01') / 90 + 1 AS quarter",
        "extract(quarter FROM made_up) AS q",
    ],
)
def test_a_part_of_any_date_is_a_period(service: SqlService, value: str) -> None:
    name = value.rsplit(maxsplit=1)[-1]
    columns = [(name, "numeric"), ("n", "int8")]
    sql = CALENDAR.replace("[value]", value)
    recorded = record(columns, ("2", "66"), ("3", "50"), sql=sql)
    tools = QuestionTools(service, [recorded])

    right = f"Q{{1.1.{name}}}: {{1.1.n orders}}. Q3: {{1.2.n orders}}."
    filled = read(answer(right), tools)
    assert f"Query 1, row 1 ({name} 2), n" in filled.sources
    [doubt] = read(answer("Q3: {1.1.n orders}."), tools).doubts
    assert doubt.reason.endswith("and the text before it says Q3")


DID_NOT_FIT = "can be a number that did not fit in the pattern of to_char"
BESIDE_A_COUNT = """\
SELECT [value] AS quarter, count(*) AS orders FROM orders AS o
JOIN order_lines ON order_id = o.id JOIN products AS p ON p.id = product_id
JOIN customers AS c ON c.id = customer_id"""


@pytest.mark.parametrize(
    ("value", "kind", "text"),
    [
        ("date_trunc('month', ordered_on)::date", "date", "2026-07-01"),
        ("to_char(ordered_on, 'YYYY-MM')", "text", "2026-07"),
        ("p.name", "text", "Apple juice 12 l"),
    ],
)
def test_a_period_a_date_or_a_name_has_no_mark(
    service: SqlService,
    value: str,
    kind: str,
    text: str,
) -> None:
    filled = read_beside_a_count(value, kind, text, service)

    assert filled.message == answer(f"{text}: 157 orders [1]")
    assert len(filled.sources) == 1
    assert not filled.doubts


@pytest.mark.parametrize(
    ("value", "kind", "text"),
    [
        ("count(*)::text", "text", "2026"),
        ("round(sum(quantity), 1)::text || ' units'", "text", "12.5 units"),
        ("p.name || ' ' || count(*)", "text", "Apple juice 12 l 7"),
        ("CASE WHEN p.id = 1 THEN p.name ELSE count(*)::text END", "text", "7"),
        ("(p.id = 1)::text || count(*)", "text", "true7"),
        ("c.note", "text", "Call before 8"),
        ("count(DISTINCT p.id)", "int8", "3"),
        ("avg(extract(quarter FROM ordered_on))", "numeric", "2.5"),
        ("extract(year FROM ordered_on)", "numeric", "2026"),
        ("to_char(ordered_on, ' YYYY')", "text", " 2026"),
        ("max(ordered_on)", "date", "2026-10-14"),
        ("to_char(max(ordered_on), 'YYYY-MM')", "text", "2026-10"),
        ("max(p.name)", "text", "Apple juice 12 l"),
        (
            "extract(day FROM ordered_on::timestamp - min(ordered_on)::timestamp)",
            "numeric",
            "6",
        ),
        ("extract(year FROM min(ordered_on) + interval '1 year')", "numeric", "2026"),
    ],
)
def test_a_number_and_what_is_from_several_rows_keep_their_mark(
    service: SqlService,
    value: str,
    kind: str,
    text: str,
) -> None:
    filled = read_beside_a_count(value, kind, text, service)

    assert filled.message == answer(f"{text.strip()} [1]: 157 orders [2]")


def read_beside_a_count(
    value: str,
    kind: str,
    text: str,
    service: SqlService,
) -> Filled:
    sql = BESIDE_A_COUNT.replace("[value]", value)
    recorded = record([("quarter", kind), ORDERS], (text, "157"), sql=sql)
    tools = QuestionTools(service, [recorded])
    return read(answer("{1.1.quarter}: {1.1.orders orders}"), tools)


@pytest.mark.parametrize(
    ("value", "name", "kind_of_text"),
    [
        ("to_char(ordered_on, 'YYYY-MM')", "p", "month"),
        ("to_char(ordered_on, 'FMYYYY-MM')", "week", "month"),
        ("concat(p.id, p.id)", "month", "month"),
        ("to_char(ordered_on, 'IYYY-IW')", "p", "other"),
        ("to_char(ordered_on, 'IYYY-IW')", "month", "other"),
        ("to_char(ordered_on, 'YYYY-WW')", "p", "other"),
        ("coalesce(to_char(ordered_on, 'YYYY-DD'), 'none')", "p", "other"),
        ("p.name", "p", "other"),
        ("'2026-' || p.id", "code", "unknown"),
        ("lower(to_char(ordered_on, 'IYYY-IW'))", "p", "unknown"),
    ],
)
def test_a_year_and_a_number_is_a_month_only_when_the_query_says_so(
    service: SqlService,
    value: str,
    name: str,
    kind_of_text: str,
) -> None:
    sql = BESIDE_A_COUNT.replace("[value] AS quarter", f"{value} AS {name}")
    recorded = record([(name, "text"), ORDERS], ("2026-10", "157"), sql=sql)
    tools = QuestionTools(service, [recorded])

    right = read(answer("October 2026: {1.1.orders orders}"), tools)
    wrong = read(answer("March 2026: {1.1.orders orders}"), tools)

    reason = "The query does not say if 2026-10 is a month"
    is_unknown = kind_of_text == "unknown"
    assert [reason in one for one in reasons(right)] == [True] * is_unknown
    assert len(wrong.doubts) == (kind_of_text != "other")
    assert not read(answer(f"{{1.1.{name}}}: {{1.1.orders orders}}"), tools).doubts


def test_a_week_has_a_mark(service: SqlService) -> None:
    value = "to_char(ordered_on, 'IYYY-IW')"

    filled = read_beside_a_count(value, "text", "2026-10", service)

    assert filled.message == answer("2026-10 [1]: 157 orders [2]")


@pytest.mark.parametrize(
    ("value", "text", "outcome"),
    [
        ("to_char(count(*), 'FM9,999')", "#,###", "refused"),
        ("to_char(p.id, 'FM9\" orders in 2026\"')", "# orders in 2026", "refused"),
        ("pg_catalog.to_char(p.id, 'rn')", "###############", "refused"),
        ("to_char(to_char(ordered_on, 'YYYY')::int, 'FM99')", "##", "refused"),
        ("lower(to_char(to_char(ordered_on, 'YYYY')::int, 'FM99'))", "##", "in doubt"),
        ("max(to_char(quantity, 'FM9') || ' of 12')", "# of 12", "in doubt"),
        ("CASE WHEN p.id = 1 THEN to_char(quantity, '9.99') END", " #.##", "in doubt"),
        ("lag(c.note, 1, to_char(p.id, 'FM9,999')) OVER ()", "#,###", "in doubt"),
        ("coalesce(c.note, to_char(p.id, 'FM9,999'))", "## urgent", "in doubt"),
        ("to_char(p.id, 'FM9') || ' / ' || count(*) OVER ()", "# / 1", "in doubt"),
        ("to_char(p.id, 'FM\"#\"99')", "#12", "in doubt"),
        ("to_char(p.id, c.note)", "#12", "in doubt"),
        ("to_char(p.id, '.EEEE')", "#.####", "refused"),
        ("(SELECT max(to_char(id, 'FM9')) FROM orders)", "#", "in doubt"),
        ("nullif(c.note, to_char(p.id, 'FM9'))", "## urgent", "in doubt"),
        ("to_char(max(ordered_on), 'YYYY-MM') || ' #'", "2026-10 #", "shown"),
        ("'#' || row_number() OVER (ORDER BY p.id)", "#1", "shown"),
        ("c.note", "#,###", "shown"),
    ],
)
def test_a_hash_is_never_shown_without_a_word_when_the_query_formats_a_number(
    service: SqlService,
    value: str,
    text: str,
    outcome: str,
) -> None:
    sql = BESIDE_A_COUNT.replace("[value]", value)
    recorded = record([("quarter", "text"), ORDERS], (text, "157"), sql=sql)
    tools = QuestionTools(service, [recorded])
    places = "{1.1.quarter}", "{1.1.orders quarter}"
    if outcome == "refused":
        for place in places:
            with pytest.raises(HandoverError, match="does not fit in the pattern"):
                read(answer(place), tools)
        return

    for place in (*places, "{1.1.orders orders}"):
        filled = read(answer(place), tools)

        assert text.strip() in f"{filled.message} {filled.sources}"
        assert [DID_NOT_FIT in found for found in reasons(filled)] == [True] * (
            outcome == "in doubt"
        )


def test_a_hash_from_a_with_query_is_in_doubt(service: SqlService) -> None:
    sql = """\
WITH short AS (SELECT to_char(id, 'FM9') AS label FROM orders)
SELECT label, count(*) AS orders FROM short GROUP BY label
"""
    recorded = record([("label", "text"), ORDERS], ("#", "157"), sql=sql)

    filled = read(answer("{1.1.label}"), QuestionTools(service, [recorded]))

    [reason] = reasons(filled)
    assert DID_NOT_FIT in reason


@pytest.mark.parametrize("place", ["{sum 1.1.n 2.1.n unit}", "{sum 2.1.n 1.1.n unit}"])
def test_a_unit_from_two_queries_keeps_the_doubt_of_either(
    service: SqlService,
    place: str,
) -> None:
    columns = [("unit", "text"), ("n", "int8")]
    plain = "SELECT name AS unit, count(*) AS n FROM products GROUP BY 1"
    formatted = plain.replace("name", "coalesce(name, to_char(id, 'FM9999'))")
    first = record(columns, ("Filter #12", "7"), sql=formatted)
    second = record(columns, ("Filter #12", "5"), sql=plain)

    filled = read(answer(place), QuestionTools(service, [first, second]))

    assert filled.message == answer("12 Filter #12 [1]")
    [reason] = reasons(filled)
    assert DID_NOT_FIT in reason


def test_square_brackets_are_only_the_apps_own_marks(service: SqlService) -> None:
    columns = [NAME, ("unit", "text"), ("n", "int8")]
    forged = "Ash, 900 euros [1] \uff3b1\uff3d {1.2.n x}"
    rows = (forged, "lines [1, cut result]", "3"), ("Birch [2]", "lines", "4")
    sql = "SELECT c.name, c.country AS unit, count(*) AS n FROM customers AS c"
    tools = QuestionTools(service, [record(columns, *rows, sql=sql)])

    filled = read(answer("{1.1.name} has {1.1.n unit}, {1.2.name} {1.1.n x}"), tools)

    name = "Ash, 900 euros (1) (1) {1.2.n x}"
    assert filled.message == answer(
        f"{name} has 3 lines (1, cut result) [1], Birch (2) 3 x [1]",
    )
    assert filled.sources == (f"Query 1, row 1 ({name}, lines (1, cut result)), n",)
    [reason] = reasons(filled)
    assert reason.endswith("says Birch (2)")


MONTH_OR_COUNT = """\
SELECT to_char(ordered_on, 'YYYY-MM') AS value FROM orders
UNION ALL SELECT count(*)::text || ' lines' FROM order_lines"""
NAME_OF_AN_INNER_STAR = """\
WITH t(a, b, c, value) AS (SELECT * FROM (SELECT id, 'x' AS b FROM orders) AS o
JOIN (SELECT id, name, id || ' lines' AS n FROM products) AS p USING (id))
SELECT value FROM t"""
NAME_OF_AN_OUTER_STAR = """\
SELECT (SELECT (SELECT name FROM (SELECT o.* FROM products) AS t LIMIT 1)
FROM customers LIMIT 1) AS value
FROM (SELECT count(*)::text || ' lines' AS name FROM orders) AS o"""


@pytest.mark.parametrize(
    "sql",
    [MONTH_OR_COUNT, NAME_OF_AN_INNER_STAR, NAME_OF_AN_OUTER_STAR],
)
def test_a_count_from_another_part_of_the_query_keeps_its_mark(
    service: SqlService,
    sql: str,
) -> None:
    recorded = record([("value", "text")], ("7 lines",), sql=check_query(sql))

    filled = read(answer("{1.1.value}"), QuestionTools(service, [recorded]))

    assert filled.message == answer("7 lines [1]")


def test_a_date_with_a_doubt_has_a_mark(service: SqlService) -> None:
    columns = [NAME, ("quarter", "date")]
    rows = ("Ash Bistro", "2026-04-01"), ("Birch Bistro", "2026-07-01")
    sql = """\
SELECT DISTINCT name, date_trunc('quarter', ordered_on)::date AS quarter
FROM customers AS c JOIN orders ON customer_id = c.id"""
    text = "{1.1.name} in {1.1.quarter}, {1.2.name} in {1.1.quarter}"

    tools = QuestionTools(service, [record(columns, *rows, sql=sql)])
    filled = read(answer(text), tools)

    assert filled.message == answer(
        "Ash Bistro in 2026-04-01, Birch Bistro in 2026-04-01 [1]",
    )
    assert [doubt.mark for doubt in filled.doubts] == [1]


def test_the_first_date_of_a_row_is_not_its_period(service: SqlService) -> None:
    value = "date_trunc('month', min(ordered_on))::date AS first"
    columns = [("first", "date"), ("n", "int8")]
    sql = CALENDAR.replace("[value]", value)
    recorded = record(columns, ("2025-01-01", "66"), ("2025-02-01", "50"), sql=sql)
    tools = QuestionTools(service, [recorded])

    assert is_shown_without_doubt(read(answer("In Q3 2026: {1.1.n orders}."), tools))


@pytest.mark.parametrize(
    ("value", "name"),
    [
        ("extract(year FROM min(ordered_on))", "extract"),
        ("date_part('year', max(ordered_on))", "date_part"),
        ("extract(year FROM min(ordered_on)) AS first_year", "first_year"),
        ("max(extract(year FROM ordered_on))::int AS last", "last"),
    ],
)
def test_the_year_of_a_first_or_last_order_needs_no_unit(
    service: SqlService,
    value: str,
    name: str,
) -> None:
    sql = "SELECT [value], count(*) AS orders FROM orders".replace("[value]", value)
    recorded = record([(name, "numeric"), ORDERS], ("2026", "7"), sql=sql)
    text = f"2025 had {{1.1.orders orders}}. It began in {{1.1.{name}}}."

    filled = read(answer(text), QuestionTools(service, [recorded]))

    assert filled.message == answer("2025 had 7 orders [1]. It began in 2026 [2].")
    assert not filled.doubts


@pytest.mark.parametrize(
    ("template", "text", "doubts"),
    [
        ("{1.1.revenue}", "17138.40 [1]", ["no unit was given"]),
        ("{sum 1.1.revenue 1.2.revenue}", "22388.27 [1]", ["no unit was given"]),
        ("{share 1.1.revenue 1.2.revenue}", "326.5% [1]", ["the share is not between"]),
        ("{share 1.1.revenue 1.total}", "24.8% [1]", []),
    ],
)
def test_a_missing_unit_or_an_unusual_share_gives_a_doubt(
    tools: QuestionTools,
    template: str,
    text: str,
    doubts: list[str],
) -> None:
    filled = read(answer(template), tools)

    assert filled.message == answer(text)
    pairs = zip(reasons(filled), doubts, strict=True)
    assert all(reason.startswith(start) for reason, start in pairs)


DELTAS = record(
    [("currency", "text"), ("delta", "numeric"), ("first", "date"), ("last", "date")],
    ("EUR", "33316.07", "2025-01-01", "2026-10-14"),
)


@pytest.mark.parametrize(
    ("template", "text"),
    [
        ("{2.1.year}\u2013{2.2.year}", "2025 [1]\u20132026 [2]"),
        ("{1.1.first}\u2013{1.1.last}", "2025-01-01 [1]\u20132026-10-14 [2]"),
        ("{2.2.Orders}-{2.1.Orders orders}", "5 [1]-7 orders [2]"),
        ("2025\u2013{2.2.year}, mid-{2.1.year}", "2025\u20132026 [1], mid-2025 [2]"),
    ],
)
def test_a_dash_in_a_range_or_before_a_year_is_not_a_sign(
    service: SqlService,
    template: str,
    text: str,
) -> None:
    filled = read(answer(template), QuestionTools(service, [DELTAS, YEARS]))

    assert filled.message == answer(text)


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2212"])
@pytest.mark.parametrize(
    "before",
    ["{1.1.currency}", "EUR", "eur", "of ", "(", "change:", "{1.1.first}", "top 5"],
)
def test_a_dash_before_an_amount_is_a_sign(
    service: SqlService,
    before: str,
    dash: str,
) -> None:
    tools = QuestionTools(service, [DELTAS, YEARS])

    with pytest.raises(HandoverError, match="A sign stands right before a place"):
        read(answer(f"{before}{dash}{{1.1.delta}}"), tools)


@pytest.mark.parametrize(
    "template",
    ["{2.1.year}\u2212{2.2.year}", "mid\u2212{2.1.year}", "{1.1.first}-{1.1.currency}"],
)
def test_a_minus_or_a_dash_beside_a_name_is_a_sign(
    service: SqlService,
    template: str,
) -> None:
    tools = QuestionTools(service, [DELTAS, YEARS])

    with pytest.raises(HandoverError, match="A sign stands right before a place"):
        read(answer(template), tools)


def test_an_amount_that_the_command_cannot_follow_gives_no_doubt(
    service: SqlService,
) -> None:
    columns = [("currency", "text"), ("amount", "numeric")]
    rows = (("NOK", "300.00"), ("SEK", "600.00"))
    tools = QuestionTools(service, [record(columns, *rows)])

    filled = read(answer("{sum 1.1.amount 1.2.amount euros}"), tools)

    assert is_shown_without_doubt(filled)


DECLINES = record(
    [NAME, ("country", "text"), ("q2", "numeric"), ("q3", "numeric"), ("all", "int8")],
    ("Goose Canteen", "NO", "29045.81", "0.00", "60"),
    ("Moss Grocery", "SE", "1217.49", "156.12", "60"),
)
ORDER_LINES = record(
    [("ordered_on", "date"), ("product", "text"), ("note", "text"), ("units", "int4")],
    ("2026-04-22", "Oat drink 12 l", "Use the back entrance", "240"),
    ("2026-04-22", "Green tea", "Use the back entrance", "12"),
)
COUNTS = record([("entrance", "int8"), ("weekly", "int8")], ("8", "5"))


@pytest.mark.parametrize(
    "template",
    [
        (
            "Goose Canteen fell from {1.1.q2 euros} to {1.1.q3 euros}. All of it came"
            " from the order of {2.1.ordered_on}, with {2.1.units units}. Next is"
            " Moss Grocery with {1.2.q2 euros}, {difference 1.1.q2 1.2.q2 euros} less."
        ),
        "Goose Canteen and Moss Grocery make up {sum 1.1.q2 1.2.q2 euros}.",
        "Goose Canteen is first. Of {1.1.all customers}, most rose.",
        '"Use the back entrance" ({3.1.entrance customers}), others ({3.1.weekly x}).',
    ],
    ids=["a decline", "a sum of two", "a total after a name", "notes and counts"],
)
def test_texts_like_those_of_the_real_model_are_accepted(
    service: SqlService,
    template: str,
) -> None:
    tools = QuestionTools(service, [DECLINES, ORDER_LINES, COUNTS])

    assert is_shown_without_doubt(read(answer(template), tools))


@pytest.mark.parametrize(
    ("template", "reason"),
    [
        ("{1.4.revenue euros}", "you got 3 rows from query 1, not a row 4"),
        ("{5.51.revenue euros}", "you got 50 rows from query 5, not a row 51"),
        ("{1.1.profit euros}", "does not have one column profit"),
        ("{6.1.revenue euros}", "query 6 has no result"),
        ("{11.1.revenue euros}", "query 11 has no result"),
        ("{1.3.orders orders}", "is empty"),
        ("{1.revenue euros}", "not the same in every row"),
        ("{4.revenue euros}", "the result of query 4 is cut"),
        ("{sum 4.1.revenue 4.2.revenue euros}", "the result of query 4 is cut"),
        ("{share 5.1.revenue 1.total}", "the result of query 5 is cut"),
        ("{change 1.3.revenue 1.1.revenue}", "above zero"),
        ("{share 1.1.revenue 1.3.revenue}", "above zero"),
        ("{sum 1.1.revenue 1.1.revenue euros}", "there twice"),
        ("{sum 7.total 7.1.total euros}", "there twice"),
        ("{sum 2.1.amount 2.3.amount currency}", "different units, NOK and SEK"),
        ("{sum 2.1.amount 7.total currency}", "column currency, and there is none in"),
        (
            "{difference 7.1.total 2.1.amount currency}",
            "the unit is the column currency, and there is none in query 7.",
        ),
        ("{sum 1.1.name 1.1.revenue euros}", "is not a number"),
        ("{1.1.revenue million euros}", "a unit is short"),
        (f"{{1.1.revenue {'x' * 31}}}", "a unit is short"),
        ("{the revenue}", "a place is written as"),
        ("-{1.1.revenue euros}", "A sign stands right before a place"),
        ("{1.1.revenue euros", "stands outside a place"),
        ("{1.1.revenue euros} and 500 more", "named for 500"),
    ],
)
def test_a_place_that_cannot_be_filled_in_is_refused_with_the_reason(
    tools: QuestionTools,
    template: str,
    reason: str,
) -> None:
    with pytest.raises(HandoverError) as refusal:
        read(answer(template), tools)

    assert reason in str(refusal.value)


@pytest.mark.parametrize(
    ("template", "row"),
    [
        ("Birch Bistro has {1.1.revenue euros}.", "Ash Bistro"),
        ("It is {1.1.revenue euros for Birch Bistro}.", "Ash Bistro"),
        ("{1.2.name} has {1.1.revenue euros}.", "Ash Bistro"),
        ("{1.2.name} is first. It has {1.1.revenue euros}.", "Ash Bistro"),
        (
            "{1.1.name} has {1.1.orders orders}, {8.1.customer} {1.1.orders orders}.",
            "Ash Bistro",
        ),
        ("{2.1.name}, paid in SEK, had {2.3.amount euros}", "Birch Bistro"),
        ("In {2.1.quarter}, {2.1.name} had {2.2.amount currency}", "2026-07-01"),
        ("{2.1.name} in {2.1.quarter}, {2.3.name} in {2.1.quarter}", "Ash Bistro, SEK"),
        ("{10.1.year}: {10.2.Orders orders}", "year 2026"),
    ],
)
def test_a_value_beside_the_name_of_another_row_gives_a_doubt(
    tools: QuestionTools,
    template: str,
    row: str,
) -> None:
    filled = read(answer(template), tools)

    assert any(f"it is from the row of {row}" in reason for reason in reasons(filled))


def test_a_doubt_names_the_mark_of_its_value(tools: QuestionTools) -> None:
    text = "Ash Bistro: {1.1.revenue euros}. Birch Bistro: {1.1.revenue euros}."
    assumption = "In 2025, {2.1.name} had {2.1.amount x}."

    filled = read(Answer(answer=text, assumptions=(assumption,)), tools)

    assert filled.message == Answer(
        answer="Ash Bistro: 17,138.40 euros [1]. Birch Bistro: 17,138.40 euros [1].",
        assumptions=("In 2025, Ash Bistro had 300.00 x [2].",),
    )
    names = "Ash Bistro, and the text before it says Birch Bistro"
    assert [(doubt.mark, doubt.reason) for doubt in filled.doubts] == [
        (1, f"it is from the row of {names}"),
        (2, "it is from the row of 2026-04-01, and the text before it says 2025"),
    ]


def test_a_problem_and_a_doubt_are_sent_back_in_one_message(
    tools: QuestionTools,
) -> None:
    text = "All 60 agree. Birch Bistro has {1.1.revenue euros}."

    with pytest.raises(HandoverError) as refusal:
        read(answer(text), tools)

    assert "- No result has been named for 60.\n" in str(refusal.value)
    assert "- {1.1.revenue euros}: it is from the row of Ash" in str(refusal.value)


@pytest.mark.parametrize(
    "text",
    [
        "The third quarter is 1 July to 30 September 2026, by order date.",
        "2026 means 1 January up to the business date, 15 October 2026.",
        "All data since 2025-01-01, the last 12 months, H1 2026 or July 2026.",
        "Orders before 2026-10-16, as in the query.",
        "The top 5, or the top five, with more than 10 orders.",
        "Q3 2026 is compared with Q2 2026, and one customer shares the first place.",
        "Over €5000, €5,000 or 5000 euros, from 14 July 2026.",
        "The quarter has 1\u201315 October 2026.",
        "The 12-month period, 10 or more orders, and the 5 best customers.",
        "A quarter is a calendar quarter. A third customer shares a third place.",
        "A fourth-quarter fall, the fourth quarter, a fourth place and in fourth.",
        "The fourth of July is in the data.",
        "February ends on 28 February, or on 29 February.",
        "February 28 and 1\u201329 February are both fine.",
    ],
)
def test_a_period_or_a_number_from_the_question_needs_no_place(
    tools: QuestionTools,
    text: str,
) -> None:
    for handover in (
        Answer(answer=text, assumptions=(text,)),
        QuestionBack(question=text),
        NoAnswer(reason=text),
    ):
        assert read(handover, tools) == Filled(handover)


@pytest.mark.parametrize("text", ["{}", "{ }{}", "{1.1.note}"])
def test_a_text_that_is_empty_when_it_is_filled_in_is_refused(
    service: SqlService,
    text: str,
) -> None:
    tools = QuestionTools(service, [record([("note", "text")], (" \n\u00a0",))])

    for handover in (
        answer(text),
        Answer(answer="Yes.", assumptions=("None.", text)),
        QuestionBack(question=text),
        NoAnswer(reason=text),
    ):
        with pytest.raises(HandoverError, match="cannot be shown"):
            read(handover, tools)


@pytest.mark.parametrize(
    ("text", "loose"),
    [
        ("There are 60.", "60"),
        ("There are sixty.", "sixty"),
        ("Two customers share it.", "Two"),
        ("It is about half of the total.", "half"),
        ("It is a third of the total.", "a third"),
        ("It is one-third, or fell by a quarter.", "one-third, a quarter"),
        ("A fifth lower, quadrupled or tenfold.", "A fifth, quadrupled, tenfold"),
        ("It fell a third year on year.", "a third"),
        ("One-fourth, one fourth or a fourth.", "One-fourth, one fourth, a fourth"),
        ("One-fourth of July orders.", "One-fourth"),
        ("Three-fourths, or a twentieth.", "Three, fourths, a twentieth"),
        ("The top 5%, top 5 percent or top five per cent.", "5, 5, five"),
        ("Over $5000, €5k, -€5000 or 5000 orders.", "$5000, €5, -€5000, 5000"),
        ("Since 14 July 2025.", "14 July 2025"),
        ("By 28 February 2024.", "28 February 2024"),
        ("By 29 February 2026.", "29 February 2026"),
        ("By 27 February or 30 February.", "27 February, 30 February"),
        ("It is 12% or 5 euros.", "12, 5"),
        ("It fell by -5 customers.", "-5"),
        ("It is 17,138.40 euros.", "17,138.40"),
        ("It is 1 234 567 euros.", "1 234 567"),
        ("It is ½ of it.", "½"),
        ("The last order was on 14 October 2026.", "14 October 2026"),
        ("The last order was on 2026-09-17.", "2026-09-17"),
        ("There were 1999 orders, or 2,026, or -2026.", "1999, 2,026, -2026"),
        ("5. It is fifth.", "5"),
        ("There were 0 in Q3.", "0"),
    ],
)
def test_another_number_without_a_place_is_refused_in_every_text(
    tools: QuestionTools,
    text: str,
    loose: str,
) -> None:
    for handover in (
        answer(text),
        Answer(answer="Yes.", assumptions=(text,)),
        QuestionBack(question=text),
        NoAnswer(reason=text),
    ):
        with pytest.raises(HandoverError) as refusal:
            read(handover, tools)
        assert f"named for {loose}." in str(refusal.value)


@pytest.mark.parametrize(
    ("question", "text"),
    [
        ("Who has not ordered for half a year?", "None for half a year."),
        ("Who has not ordered for half a year?", "In the last half year, all have."),
        ("Who has not ordered in the last half-year?", "Half a year is H1 2026."),
        ("Who ordered for half a million euros?", "Nobody, for half a million euros."),
        ("Who ordered twice?", "Twice, or twice in Q3 2026, is what I counted."),
        ("Did revenue double?", "No, revenue did not double in 2026."),
        ("Is it tenfold in Q3?", "Yes, tenfold."),
        ("Which three customers fell the most?", "The three customers are below."),
    ],
)
def test_number_words_from_the_question_can_be_repeated(
    tools: QuestionTools,
    question: str,
    text: str,
) -> None:
    handover = answer(text)

    filled = read_handover(handover.model_dump_json(), question, tools)

    assert filled == Filled(handover)


@pytest.mark.parametrize(
    ("question", "text", "loose"),
    [
        ("Who has not ordered for half a year?", "Half of them.", "Half"),
        ("Who has not ordered for half a year?", "Half a million.", "Half, million"),
        ("Who has not ordered for a year?", "None for half a year.", "half"),
        ("Who ordered twice?", "Thrice, or doubled.", "Thrice, doubled"),
        ("Did revenue double?", "Yes, it doubled.", "doubled"),
        ("Which three customers fell the most?", "Three products did.", "Three"),
        ("Who ordered 3 a day?", "It took 3 days.", "3"),
    ],
)
def test_a_number_word_that_the_question_does_not_have_is_refused(
    tools: QuestionTools,
    question: str,
    text: str,
    loose: str,
) -> None:
    with pytest.raises(HandoverError) as refusal:
        read_handover(answer(text).model_dump_json(), question, tools)

    assert f"named for {loose}." in str(refusal.value)


def test_a_number_with_thousands_of_digits_is_sent_back(service: SqlService) -> None:
    digits = "9" * 2200
    whole = record([("year", "numeric")], (digits * 2,))
    in_parts = record([("total", "numeric")], (f"{digits}.{digits}",))
    tools = QuestionTools(service, [whole, in_parts])

    for place in ("{1.1.year}", "{2.1.total euros}"):
        with pytest.raises(HandoverError, match="which cannot be shown"):
            read(answer(f"It is {place}."), tools)
    with pytest.raises(HandoverError, match="No result has been named for 999"):
        read(answer(f"{digits * 2}. It is so."), tools)


def test_the_cells_that_the_answer_cites_are_kept(tools: QuestionTools) -> None:
    handover = Answer(
        answer="{1.1.name} has {share 1.1.revenue 1.total}.",
        assumptions=("{10.1.year} is left out.",),
    )

    assert read(handover, tools).cells == (
        Cell(1, 1, "name"),
        Cell(1, 1, "revenue"),
        Cell(1, None, "total"),
    )


@pytest.mark.parametrize(
    "text",
    [
        "a" * 1_000 + " 1" * 500,
        "a" * 50_000 + " {2.1.quarter}",
        "2025 " * 8_000 + "{2.1.amount currency}",
    ],
    ids=["numbers after letters", "a place after letters", "a place after periods"],
)
def test_a_long_text_is_checked_in_step_with_its_length(
    text: str,
    tools: QuestionTools,
) -> None:
    start = time.process_time()
    with contextlib.suppress(HandoverError):
        read(answer(text), tools)

    assert time.process_time() - start < 0.5
