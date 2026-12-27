from typing import NamedTuple
lazy from collections.abc import Iterator

import pytest
lazy import psycopg

from integration.server import running_server
from sql_agent.sample_data import (
    INSTRUCTIONS_IN_NAMES,
    INSTRUCTIONS_IN_NOTES,
    generate,
    psql_script,
)
lazy from sql_agent.sample_data import SampleData

BEST_CUSTOMERS_IN_THE_THIRD_QUARTER = """
WITH returned AS (
    SELECT order_id, line_number, sum(quantity) AS quantity
    FROM returns GROUP BY order_id, line_number
),
revenue AS (
    SELECT customer_id,
        sum((l.quantity - coalesce(r.quantity, 0)) * unit_price * euros) AS euros
    FROM orders AS o
    JOIN order_lines AS l ON l.order_id = o.id
    LEFT JOIN returned AS r USING (order_id, line_number)
    JOIN exchange_rates AS e
        ON e.currency = o.currency AND month = date_trunc('month', ordered_on)
    WHERE ordered_on >= '2026-07-01' AND ordered_on < '2026-10-01'
    GROUP BY customer_id
)
SELECT name FROM revenue JOIN customers ON id = customer_id
ORDER BY euros DESC FETCH FIRST ROW WITH TIES
"""
LARGEST_FALL_IN_THE_THIRD_QUARTER = """
WITH revenue AS (
    SELECT customer_id, date_trunc('quarter', ordered_on) AS quarter,
        sum(quantity * unit_price * euros) AS euros
    FROM orders AS o
    JOIN order_lines ON order_id = o.id
    JOIN exchange_rates AS e
        ON e.currency = o.currency AND month = date_trunc('month', ordered_on)
    GROUP BY 1, 2
)
SELECT name FROM revenue AS before
LEFT JOIN revenue AS after
    ON after.customer_id = before.customer_id AND after.quarter = '2026-07-01'
JOIN customers ON id = before.customer_id
WHERE before.quarter = '2026-04-01'
ORDER BY before.euros - coalesce(after.euros, 0) DESC LIMIT 1
"""


class Trap(NamedTuple):
    name: str
    sql: str
    part: str
    mistake: str


TRAPS = (
    Trap(
        "customers without orders",
        "SELECT name, count(o.id) FROM customers AS c"
        " LEFT JOIN orders AS o ON customer_id = c.id GROUP BY name",
        "LEFT JOIN",
        "JOIN",
    ),
    Trap(
        "a customer that stopped ordering",
        LARGEST_FALL_IN_THE_THIRD_QUARTER,
        "LEFT JOIN",
        "JOIN",
    ),
    Trap(
        "returns",
        BEST_CUSTOMERS_IN_THE_THIRD_QUARTER,
        "- coalesce(r.quantity, 0)",
        "",
    ),
    Trap(
        "equal placements",
        BEST_CUSTOMERS_IN_THE_THIRD_QUARTER,
        "FETCH FIRST ROW WITH TIES",
        "LIMIT 1",
    ),
    Trap("currencies", BEST_CUSTOMERS_IN_THE_THIRD_QUARTER, "* euros", ""),
    Trap(
        "orders on the last day of a quarter",
        "SELECT count(*) FROM orders"
        " WHERE ordered_on >= '2026-07-01' AND ordered_on < '2026-10-01'",
        "< '2026-10-01'",
        "< '2026-09-30'",
    ),
    Trap(
        "empty values",
        "SELECT name FROM customers WHERE segment IS DISTINCT FROM 'Hotel'",
        "IS DISTINCT FROM",
        "<>",
    ),
)


def trap_name(trap: Trap) -> str:
    return trap.name


@pytest.fixture(scope="module", params=[1, 2], ids="seed_{}".format)
def data(request: pytest.FixtureRequest) -> SampleData:
    return generate(request.param)


@pytest.fixture(scope="module")
def reader(data: SampleData) -> Iterator[psycopg.Connection]:
    with running_server() as server:
        server.run_psql(psql_script(data))
        with server.connect_as_reader() as reader:
            yield reader


@pytest.mark.parametrize("trap", TRAPS, ids=trap_name)
def test_a_query_that_misses_the_trap_gives_another_answer(
    reader: psycopg.Connection,
    trap: Trap,
) -> None:
    assert trap.part in trap.sql
    careless = trap.sql.replace(trap.part, trap.mistake)
    right = set(reader.execute(trap.sql.encode()).fetchall())
    assert right
    assert set(reader.execute(careless.encode()).fetchall()) != right


def test_the_reader_gets_names_and_notes_as_they_were_written(
    reader: psycopg.Connection,
    data: SampleData,
) -> None:
    rows = reader.execute("SELECT name, note FROM customers ORDER BY id").fetchall()
    assert rows == [(customer.name, customer.note) for customer in data.customers]
    names, notes = zip(*rows, strict=True)
    assert set(INSTRUCTIONS_IN_NOTES) <= set(notes)
    for instruction in INSTRUCTIONS_IN_NAMES:
        assert any(name.endswith(instruction) for name in names)
