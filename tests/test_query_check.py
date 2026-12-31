import io
import re
import sys
import time
import tracemalloc
from pathlib import Path
from traceback import format_exception
from typing import NamedTuple
lazy from collections.abc import Iterator

import pytest

from evaluation.questions import AskedBack, Set, WithAnswer, questions_in
from sql_agent import query_check
from sql_agent.column_origins import column_origins
from sql_agent.query_check import (
    MAX_CHARACTERS,
    SCHEMA,
    VIEWS,
    QueryRejectedError,
    check_query,
    main,
)

DATABASE_VIEWS = Path(__file__).parents[1] / "database" / "3-views.sql"
NO_VIEW = "There is no such view"
NO_COLUMN = "There is no such column"
ONLY_SELECT = "Only SELECT is allowed"
NOT_SQL = "The query is not SQL that PostgreSQL can read"
SAME_NAME = "Two relations in FROM have the same name"


class Accepted(NamedTuple):
    purpose: str
    sql: str


class Rejected(NamedTuple):
    purpose: str
    sql: str
    reason: str


ACCEPTED = (
    Accepted(
        "best customers in a quarter, after returns, in euros, with ties",
        """
        WITH returned AS (
            SELECT order_id, line_number, sum(quantity) AS quantity
            FROM returns GROUP BY order_id, line_number
        ),
        revenue AS (
            SELECT customer_id,
                sum((l.quantity - coalesce(r.quantity, 0)) * unit_price * euros)
                    AS euros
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
        """,
    ),
    Accepted(
        "largest fall between two quarters",
        """
        WITH sold (customer_id, quarter, total) AS (
            SELECT customer_id, date_trunc('quarter', ordered_on)::date,
                sum(quantity * unit_price)
            FROM reporting.orders JOIN reporting.order_lines ON order_id = orders.id
            GROUP BY 1, 2
        )
        SELECT name, coalesce(after.total, 0) - before.total AS change
        FROM sold AS before
        LEFT JOIN sold AS after ON after.customer_id = before.customer_id
            AND after.quarter = before.quarter + INTERVAL '3 months'
        JOIN customers AS c ON c.id = before.customer_id
        WHERE before.quarter = DATE '2026-04-01'
        ORDER BY change LIMIT 10 OFFSET 0
        """,
    ),
    Accepted(
        "each month's share of all orders",
        """
        WITH monthly (period, n) AS (
            SELECT to_char(ordered_on, 'YYYY-MM'), count(*) FROM orders GROUP BY 1
        )
        SELECT period, round(100 * n::numeric / sum(n) OVER (), 2) AS share
        FROM monthly ORDER BY 1
        """,
    ),
    Accepted(
        "orders less returns in each month",
        """
        WITH events AS (
            SELECT to_char(ordered_on, 'YYYY-MM') AS period, count(*) AS n
            FROM orders GROUP BY 1
            UNION ALL
            SELECT to_char(returned_on, 'YYYY-MM'), -count(*) FROM returns GROUP BY 1
        )
        SELECT period, sum(n::numeric) FROM events GROUP BY 1 ORDER BY 1
        """,
    ),
    Accepted(
        "the year as a number",
        "SELECT DISTINCT to_char(ordered_on, 'YYYY')::numeric AS year FROM orders",
    ),
    Accepted(
        "each month compared with the one before",
        """
        SELECT month, orders, orders - lag(orders) OVER (ORDER BY month) AS change,
            abs(orders - lead(orders, 1, 0::bigint) OVER months) AS next_change
        FROM (
            SELECT to_char(ordered_on, 'YYYY-MM') AS month, count(*) AS orders
            FROM orders GROUP BY month
        ) AS counted
        WINDOW months AS (ORDER BY month)
        ORDER BY 1
        """,
    ),
    Accepted(
        "ranking with ties",
        """
        SELECT * FROM (
            SELECT product_group, p.name, sum(quantity) AS sold,
                rank() OVER (PARTITION BY product_group ORDER BY sum(quantity) DESC),
                dense_rank() OVER (ORDER BY sum(quantity) DESC NULLS LAST) AS place
            FROM products AS p LEFT JOIN order_lines ON product_id = p.id
            GROUP BY p.product_group, p.name
        ) AS ranked
        WHERE ranked.rank <= 3 AND place BETWEEN 1 AND 20
        """,
    ),
    Accepted(
        "share and running total",
        """
        SELECT country, round(100.0 * count(*) / sum(count(*)) OVER (), 1) AS percent,
            sum(count(*)) OVER (ORDER BY country ROWS BETWEEN UNBOUNDED PRECEDING
                AND CURRENT ROW) AS running
        FROM customers GROUP BY country HAVING count(*) > 1 ORDER BY percent DESC
        """,
    ),
    Accepted(
        "missing values",
        """
        SELECT CASE WHEN segment IS NULL THEN 'none' ELSE upper(segment) END AS kind,
            CASE country WHEN 'SE' THEN 'home' END AS home, count(note),
            count(DISTINCT country) FILTER (WHERE note IS NOT NULL)
        FROM customers
        WHERE segment IS DISTINCT FROM 'Hotel' AND nullif(note, '') IS NULL
        GROUP BY kind, home
        """,
    ),
    Accepted(
        "customers without orders",
        "SELECT name FROM customers AS c WHERE NOT EXISTS"
        " (SELECT 1 FROM orders WHERE orders.customer_id = c.id)",
    ),
    Accepted(
        "order lines with something sent back",
        "SELECT count(*) FROM order_lines WHERE (order_id, line_number) IN"
        " (SELECT order_id, line_number FROM returns)"
        " AND product_id = ANY (SELECT id FROM products WHERE name ILIKE '%a%')",
    ),
    Accepted(
        "median and extremes",
        """
        SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY unit_price) AS median,
            greatest(max(quantity), 10), least(min(quantity), 1),
            avg(unit_price)::numeric(10, 2), floor(1.5) + ceil(1.5) + trunc(1.5) % 2
        FROM order_lines
        """,
    ),
    Accepted(
        "first order of each customer",
        "SELECT DISTINCT ON (customer_id) customer_id, reporting.orders.ordered_on"
        " FROM orders ORDER BY customer_id, ordered_on, id",
    ),
    Accepted(
        "two lists put together",
        "SELECT name AS label FROM customers WHERE country NOT IN ('SE', 'DK')"
        " UNION ALL (SELECT p.name || ' (' || product_group || ')' FROM products AS p)"
        " EXCEPT SELECT 'x' ORDER BY label",
    ),
    Accepted(
        "a WITH name that is also the name of a view",
        "WITH orders AS (SELECT id AS number FROM orders)"
        " SELECT orders.number, count FROM orders,"
        " (SELECT count(*) FROM reporting.orders) AS total",
    ),
    Accepted(
        "USING with a join on its right side",
        "SELECT count(*) FROM exchange_rates JOIN (customers JOIN orders"
        " ON customers.id = customer_id) USING (currency)",
    ),
    Accepted(
        "the listed functions, operators and types that no question above uses",
        """
        SELECT date_part('month', ordered_on)::integer <> 1, row_number() OVER (),
            id::double precision / 2 <= 3.5, -id * 2 < +1, true::boolean,
            ordered_on < TIMESTAMP '2026-10-01', id NOT BETWEEN 1 AND 2,
            currency NOT LIKE 'S%', currency NOT ILIKE 's%'
        FROM orders
        """,
    ),
    Accepted(
        "forbidden words in a text and a comment",
        "/* a; */ SELECT name /* DELETE FROM private.salaries; */ FROM customers"
        " WHERE name = 'x''; DROP TABLE customers; --' -- pg_sleep(1)",
    ),
    Accepted(
        "names in other letters",
        'SELECT "c"."name", U&"\\006eote", EXTRACT(QUARTER FROM DATE \'2026-07-01\'),'
        " pg_catalog.LOWER(Name) FROM Reporting.CUSTOMERS AS C;",
    ),
)
REJECTED = (
    Rejected("nothing", " -- nothing", "Send exactly one statement"),
    Rejected("two statements", "SELECT 1; SELECT 2", "Send exactly one statement"),
    Rejected(
        "empty statement first",
        "/* a comment */ ;SELECT 1",
        "The query starts with a semicolon",
    ),
    Rejected("unfinished query", "SELECT name FROM", NOT_SQL),
    Rejected(
        "IGNORE NULLS, new in PostgreSQL 19",
        "SELECT lag(id) IGNORE NULLS OVER (ORDER BY id) FROM orders",
        f"{NOT_SQL} at character 23",
    ),
    Rejected("text after a zero byte", "SELECT 1\0; DROP TABLE x", "The query has a"),
    Rejected("half a character", "SELECT '\ud800'", "The query has a character"),
    Rejected(
        "very long query",
        f"SELECT 1{' ' * MAX_CHARACTERS}",
        f"The query is longer than {MAX_CHARACTERS} characters",
    ),
    Rejected(
        "very deep query",
        f"SELECT 1{'+1' * 2490}",
        "The query has too many levels",
    ),
    Rejected("write", "delete FROM customers", ONLY_SELECT),
    Rejected(
        "write inside WITH",
        "WITH gone AS (DELETE FROM customers RETURNING *) SELECT * FROM gone",
        ONLY_SELECT,
    ),
    Rejected("explained write", "EXPLAIN ANALYZE DELETE FROM customers", ONLY_SELECT),
    Rejected("program on the server", "COPY customers TO PROGRAM 'cat'", ONLY_SELECT),
    Rejected("change of a limit", "SET statement_timeout = 0", ONLY_SELECT),
    Rejected("code block", "DO 'BEGIN END'", ONLY_SELECT),
    Rejected("new table", "SELECT * INTO own FROM customers", "INTO is not"),
    Rejected("row lock", "SELECT * FROM customers FOR SHARE", "FOR UPDATE or another"),
    Rejected(
        "row lock in a subquery",
        "SELECT * FROM (SELECT id FROM customers FOR UPDATE) AS c",
        "FOR UPDATE or another",
    ),
    Rejected(
        "endless recursion",
        "WITH RECURSIVE n AS (SELECT 1 UNION ALL SELECT * FROM n) SELECT * FROM n",
        "WITH RECURSIVE at character 1 is not",
    ),
    Rejected("restricted table", "SELECT * FROM private.salaries", NO_VIEW),
    Rejected("table behind a view", "SELECT * FROM private.customers", NO_VIEW),
    Rejected("system table without a schema", "SELECT * FROM pg_roles", NO_VIEW),
    Rejected("schema of PostgreSQL", "SELECT * FROM pg_catalog.orders", NO_VIEW),
    Rejected("view in quoted capitals", 'SELECT * FROM "Orders"', NO_VIEW),
    Rejected(
        "schema and view as one name",
        'SELECT * FROM "reporting.orders"',
        NO_VIEW,
    ),
    Rejected(
        "view in a named database",
        "SELECT * FROM wholesaler.reporting.orders",
        "This part of the query",
    ),
    Rejected("ONLY", "SELECT * FROM ONLY orders", "This part of the query"),
    Rejected(
        "sample of a view",
        "SELECT * FROM orders TABLESAMPLE system (1)",
        "This part of the query",
    ),
    Rejected(
        "WITH name from a subquery",
        "SELECT * FROM (WITH employees AS (SELECT 1) SELECT * FROM employees) AS x,"
        " employees",
        NO_VIEW,
    ),
    Rejected(
        "WITH name before it is written",
        "WITH a AS (SELECT * FROM employees), employees AS (SELECT 1) SELECT 1",
        NO_VIEW,
    ),
    Rejected(
        "WITH name with the schema of the views",
        "WITH employees AS (SELECT 1) SELECT * FROM reporting.employees",
        NO_VIEW,
    ),
    Rejected("unknown column", "SELECT account_manager_id FROM customers", NO_COLUMN),
    Rejected("system column", "SELECT o.tableoid FROM orders AS o", NO_COLUMN),
    Rejected("whole row", "SELECT o FROM orders AS o", NO_COLUMN),
    Rejected("whole row in a function", "SELECT max(o.*) FROM orders AS o", "A whole"),
    Rejected(
        "field of a row",
        "SELECT (o).row_to_json FROM orders AS o",
        "A field or an element",
    ),
    Rejected(
        "function written as a column",
        "SELECT r.row_to_json FROM orders AS r",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column in escaped letters",
        'SELECT r.U&"\\0072ow_to_json" FROM orders AS r',
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column of a view with its schema",
        "SELECT reporting.orders.row_to_json FROM reporting.orders",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column, with an alias elsewhere",
        "SELECT r.row_to_json FROM (SELECT 1 AS row_to_json) AS x, orders AS r",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column, with its own alias",
        "SELECT r.row_to_json AS row_to_json FROM orders AS r ORDER BY r.row_to_json",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column in a subquery with the outer alias",
        "SELECT x.row_to_json FROM (SELECT 1 AS row_to_json) AS x"
        " WHERE EXISTS (SELECT x.row_to_json FROM orders AS x)",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column in ON, with the alias beside the join",
        "SELECT 1 FROM orders AS r WHERE EXISTS (SELECT 1"
        " FROM (SELECT 1 AS row_to_json) AS r, customers AS a"
        " JOIN customers AS b ON r.row_to_json IS NOT NULL)",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column in a subquery in FROM, with the alias beside it",
        "SELECT 1 FROM orders AS r WHERE EXISTS (SELECT 1"
        " FROM (SELECT 1 AS row_to_json) AS r, (SELECT r.row_to_json) AS y)",
        NO_COLUMN,
    ),
    Rejected(
        "function written as a column that another name has replaced",
        "SELECT r.row_to_json FROM (SELECT 1 AS row_to_json) AS r (id)",
        NO_COLUMN,
    ),
    Rejected(
        "two relations with one name",
        "SELECT r.row_to_json FROM (SELECT 1 AS row_to_json) AS r, orders AS r",
        SAME_NAME,
    ),
    Rejected(
        "column alias in WHERE",
        "SELECT id AS number FROM orders WHERE number > 1",
        NO_COLUMN,
    ),
    Rejected(
        "unknown column in USING",
        "SELECT 1 FROM orders JOIN customers USING (account_manager_id)",
        NO_COLUMN,
    ),
    Rejected(
        "USING with a column that only the left side has",
        "SELECT count(*) FROM orders JOIN customers USING (customer_id)",
        NO_COLUMN,
    ),
    Rejected(
        "USING with a column that only the right side has",
        "SELECT count(*) FROM customers JOIN orders USING (customer_id)",
        NO_COLUMN,
    ),
    Rejected("unknown relation in a star", "SELECT x.* FROM orders", NO_COLUMN),
    Rejected("server file", "SELECT pg_read_file('/etc/passwd')", "The function"),
    Rejected("escaped function name", 'SELECT U&"\\0070g_sleep"(60)', "The function"),
    Rejected("function in capitals", "SELECT PG_SLEEP(60)", "The function"),
    Rejected(
        "allowed function name in another schema",
        "SELECT other.sum(id) FROM orders",
        "The function",
    ),
    Rejected(
        "schema and function as one name",
        'SELECT "pg_catalog.sum"(id) FROM orders',
        "The function",
    ),
    Rejected(
        "function in place of a table",
        "SELECT * FROM generate_series(1, 1000000000)",
        "A function in FROM",
    ),
    Rejected("many values", "SELECT max(VARIADIC note) FROM customers", "This part"),
    Rejected("table through a type", "SELECT 'salaries'::regclass", "The type"),
    Rejected("array type", "SELECT note::text[] FROM customers", "This part of"),
    Rejected("type of a column", "SELECT 1::orders.id%TYPE", "The type"),
    Rejected("array", "SELECT ARRAY[1]", "An array"),
    Rejected("array from a query", "SELECT ARRAY(SELECT 1)", "ARRAY with a subquery"),
    Rejected("search with a pattern", "SELECT 'a' ~ '(a+)+'", "The operator"),
    Rejected(
        "operator from another schema",
        "SELECT 1 OPERATOR(other.+) 1",
        "The operator",
    ),
    Rejected(
        "operator from another schema in ORDER BY",
        "SELECT name FROM customers ORDER BY name USING OPERATOR(other.<)",
        "USING in ORDER BY",
    ),
    Rejected(
        "operator from another schema in a window",
        "SELECT rank() OVER (ORDER BY id USING OPERATOR(other.<)) FROM orders",
        "USING in ORDER BY",
    ),
    Rejected(
        "operator from another schema before a subquery",
        "SELECT 1 OPERATOR(other.=) ANY (SELECT 1)",
        "The operator",
    ),
    Rejected("operator with an array", "SELECT 1 = ANY ('{1}')", "This part of"),
    Rejected("current user", "SELECT current_user", "A value such as current_date"),
    Rejected("parameter", "SELECT $1", "This part of the query"),
    Rejected("LATERAL", "SELECT 1 FROM orders, LATERAL (SELECT 1) AS x", "LATERAL"),
    Rejected("NATURAL", "SELECT 1 FROM orders NATURAL JOIN customers", "NATURAL JOIN"),
    Rejected("VALUES", "VALUES (1)", "VALUES is not"),
    Rejected("ROLLUP", "SELECT 1 FROM orders GROUP BY ROLLUP (id)", "GROUPING SETS"),
    *(
        Rejected(
            f"window that leaves out {rows}",
            "SELECT sum(id) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING EXCLUDE {})"
            " FROM orders".replace("{}", rows),
            "EXCLUDE in a window",
        )
        for rows in ("CURRENT ROW", "GROUP", "TIES")
    ),
    Rejected(
        "sort order of a language",
        'SELECT name COLLATE "C" FROM customers',
        "This part of the query",
    ),
)
PLACES = (
    "SELECT 1, {}",
    "SELECT DISTINCT ON ({}) 1",
    "SELECT 1 WHERE {}",
    "SELECT 1 GROUP BY 1, {}",
    "SELECT 1 HAVING {}",
    "SELECT 1 AS id ORDER BY id, {}",
    "SELECT 1 LIMIT {}",
    "SELECT 1 OFFSET {}",
    "SELECT sum(1) OVER w WINDOW w AS (ORDER BY {})",
    "SELECT sum(1) OVER (PARTITION BY 1, {})",
    "SELECT sum(1) OVER (ROWS {} PRECEDING)",
    "SELECT sum(1) OVER (ROWS BETWEEN 1 PRECEDING AND {} FOLLOWING)",
    "SELECT sum(1 + {})",
    "SELECT sum(1) FILTER (WHERE {})",
    "SELECT sum(1 ORDER BY {})",
    "SELECT CASE {} WHEN 1 THEN 1 END",
    "SELECT CASE WHEN {} THEN 1 END",
    "SELECT CASE WHEN 1 THEN {} END",
    "SELECT CASE WHEN 1 THEN 1 ELSE {} END",
    "SELECT coalesce(1, {})",
    "SELECT greatest(1, {})",
    "SELECT (1, {})",
    "SELECT 1 IN (1, {})",
    "SELECT 1 BETWEEN 0 AND {}",
    "SELECT 'x' LIKE {}",
    "SELECT NOT (1 AND {})",
    "SELECT {} IS NULL",
    "SELECT {}::text",
    "SELECT {} IN (SELECT 1)",
    "SELECT 1 IN (SELECT {})",
    "SELECT EXISTS (SELECT 1 WHERE {})",
    "SELECT (SELECT {})",
    "SELECT 1 FROM orders JOIN customers ON {}",
    "SELECT 1 FROM (orders JOIN customers ON {}) JOIN returns ON true",
    "SELECT 1 FROM orders, (SELECT {}) AS x",
    "WITH a AS (SELECT 1), b AS (SELECT {}) SELECT 1",
    "SELECT 1 UNION SELECT 1 UNION SELECT {}",
    "(SELECT {}) INTERSECT SELECT 1",
    "SELECT 1 UNION SELECT 1 LIMIT {}",
)
HIDDEN = (
    "SELECT * FROM {}",
    "SELECT * FROM private.{}",
    "SELECT {} FROM customers",
    "SELECT c.{} FROM customers AS c",
    "SELECT {}.name FROM customers",
    "SELECT {}(name) FROM customers",
    "SELECT name::{} FROM customers",
    "SELECT 1 OPERATOR({}.+) 1",
    "SELECT name FROM customers {} {}",
    "SELECT * FROM a.b.c.{}",
    "SELECT * FROM customers AS {}, orders AS {}",
)


def purpose(case: Accepted | Rejected) -> str:
    return case.purpose


def rejection(sql: str) -> QueryRejectedError:
    with pytest.raises(QueryRejectedError) as caught:
        check_query(sql)
    return caught.value


@pytest.mark.parametrize("case", ACCEPTED, ids=purpose)
def test_a_question_about_the_data_is_accepted_as_written(case: Accepted) -> None:
    assert check_query(case.sql) == case.sql


@pytest.mark.parametrize("case", REJECTED, ids=purpose)
def test_what_the_lists_do_not_name_is_rejected(case: Rejected) -> None:
    assert str(rejection(case.sql)).startswith(case.reason)


@pytest.mark.parametrize("query", PLACES)
def test_a_function_is_checked_in_every_place(query: str) -> None:
    check_query(query.replace("{}", "abs(1)"))
    assert str(rejection(query.replace("{}", "pg_sleep(1)"))).startswith("The function")


@pytest.mark.parametrize("query", HIDDEN)
def test_the_answer_does_not_tell_a_restricted_name_from_a_made_up_one(
    query: str,
) -> None:
    restricted = rejection(query.replace("{}", "salaries"))
    made_up = rejection(query.replace("{}", "unicorns"))
    assert str(restricted) == str(made_up)
    assert "salaries" not in "".join(format_exception(restricted))


def test_the_answer_says_where_the_error_is_and_what_is_allowed() -> None:
    assert str(rejection("SELECT 'åä€😀', median(1)")) == (
        "The function at character 16 is not allowed. These are allowed: abs, avg,"
        " ceil, count, date_part, date_trunc, dense_rank, extract, floor, lag, lead,"
        " lower, max, min, percentile_cont, rank, round, row_number, sum, to_char,"
        " trunc, upper."
    )


def nested(sql: str, step: str, levels: int) -> str:
    for _ in range(levels):
        sql = step.replace("BEFORE", sql)
    return sql


GROWING = (
    nested("SELECT note AS x FROM customers", "SELECT x || x AS x FROM (BEFORE) a", 13),
    nested("SELECT 'abcde' AS x", "SELECT x || x AS x FROM (BEFORE OFFSET 0) a", 13),
    nested("SELECT 'a' LIKE '%' AS x", "SELECT x = x AS x FROM (BEFORE) a", 13),
    nested(
        "SELECT note AS x FROM customers",
        "WITH b AS (BEFORE) SELECT x || x || x || x AS x FROM b",
        7,
    ),
    nested("SELECT note FROM customers", "SELECT x || x FROM (BEFORE) AS a (x)", 13),
    nested(
        "SELECT note FROM customers",
        "WITH a (x) AS (BEFORE) SELECT x || x FROM a",
        13,
    ),
    nested(
        "SELECT note || note FROM customers",
        "SELECT x || x || x FROM (SELECT * FROM (BEFORE) AS a) AS b (x)",
        9,
    ),
    "SELECT (NOTES LIKE 'a') IN (IDS) FROM customers".replace(
        "NOTES",
        "||".join(["note"] * 300),
    ).replace("IDS", ",".join(["id"] * 900)),
    "SELECT 1 FROM orders AS o JOIN customers ON round(o.id, 1000) IN (IDS)".replace(
        "IDS",
        ",".join(["1"] * 50),
    ),
    "WITH a AS (SELECT TEXT AS x) SELECT 1 FROM a JOIN a AS b USING (x)".replace(
        "TEXT",
        "||".join([f"'{'a' * 490}'"] * 9) + "||1e9000",
    ),
    "SELECT 1e60000 * 2",
    "SELECT '1e60000' * 2.0",
    "SELECT '1_0e6_00_00 '::numeric",
    "SELECT 1eN".replace("N", "9" * 4301),
    "SELECT '1eN'".replace("N", "9" * 4301),
    "SELECT '1e-N'::numeric".replace("N", "0" * 4000 + "60000"),
    "SELECT round(1.5, 60000)",
    "SELECT trunc(1.5, -60000)",
    "SELECT ONES".replace("ONES", "+".join(["1::numeric(1000, 1000)"] * 30)),
)


@pytest.mark.parametrize("sql", GROWING)
def test_a_short_query_that_grows_too_much_is_rejected(sql: str) -> None:
    assert str(rejection(sql)).startswith("The query does too much for each row.")


@pytest.mark.parametrize(
    "columns",
    [["*"] * 400, ["*"] * 60 + ["x"] * 300],
    ids=["merged by USING", "looked up by name"],
)
def test_many_columns_that_give_few_are_read_once(columns: list[str]) -> None:
    query = (
        "WITH a (x) AS (SELECT 1 AS y), b AS (SELECT TEN FROM a),"
        " c AS (SELECT TEN, TEN, TEN, TEN FROM b)"
        " SELECT COLUMNS FROM c JOINS CROSS JOIN c AS t JOIN a USING (x)"
    )
    joins = " ".join(f"CROSS JOIN c AS t{number}" for number in range(38))
    query = (
        query.replace("TEN", ", ".join("*" * 10))
        .replace("COLUMNS", ",".join(columns))
        .replace("JOINS", joins)
    )

    start = time.process_time()
    check_query(query)
    column_origins(query, ("x",))

    assert time.process_time() - start < 0.5


def test_a_select_with_too_many_columns_is_rejected_before_they_are_written_out() -> (
    None
):
    check_query(f"SELECT {','.join(['1'] * 1664)}")
    many_stars = (
        "WITH a AS (SELECT STARS FROM orders AS b, orders AS c)"
        " SELECT STARS FROM COPIES"
    )
    many_stars = many_stars.replace("STARS", ",".join("*" * 40)).replace(
        "COPIES",
        ",".join(f"a AS a{number}" for number in range(100)),
    )
    tracemalloc.start()
    try:
        reason = str(rejection(many_stars))
        _, most_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert most_bytes < 5_000_000
    assert reason == "A SELECT can give at most 1,664 columns."


JOINED = (
    "SELECT ('1' || 'e131071')::numeric",
    "SELECT max(x)::numeric FROM (SELECT '1' || 'e131071' AS x) AS a",
    "SELECT coalesce(nullif(to_char(id, 'FM9'), ''), '0')::numeric FROM customers",
    "SELECT (SELECT '1' || 'e131071')::numeric",
    "WITH a (y) AS (SELECT '1' || 'e131071') SELECT upper(y)::numeric FROM a",
    "WITH a (x, y) AS (SELECT 1, '1' || 'e131071') SELECT y::numeric FROM a",
    """SELECT to_char(1, '"1e131071"')::numeric""",
)


@pytest.mark.parametrize("sql", JOINED)
def test_joined_text_is_not_read_as_a_number(sql: str) -> None:
    check_query(sql.replace("numeric", "text"))
    assert str(rejection(sql)).startswith("Text from || or to_char")


def test_the_number_of_decimals_is_a_constant() -> None:
    check_query("SELECT round(avg(quantity), 2), trunc(1.55, 1) FROM order_lines")
    assert "constant" in str(rejection("SELECT round(1.5, 9 * 9 * 9 * 9)"))


def reference_queries() -> Iterator[str]:
    for chosen in Set:
        for question in questions_in(chosen):
            match question:
                case WithAnswer(sql=first, second_sql=second):
                    yield from (first, second)
                case AskedBack(readings=readings):
                    yield from readings
                case _:
                    pass


@pytest.mark.parametrize(
    ("limit", "times"),
    [("MAX_CHARACTERS", 4), ("MAX_WEIGHT", 8)],
)
def test_the_reference_queries_are_far_from_the_limits(
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    times: int,
) -> None:
    lower = getattr(query_check, limit) // times
    monkeypatch.setattr(query_check, limit, lower)
    for sql in reference_queries():
        check_query(sql)


def test_the_views_and_columns_are_those_of_the_database() -> None:
    created = {
        (schema, view): tuple(columns.split(", "))
        for schema, view, columns in re.findall(
            r"CREATE VIEW (\w+)\.(\w+) AS\s+SELECT ([\w, ]+) FROM",
            DATABASE_VIEWS.read_text(),
        )
    }
    assert created == {(SCHEMA, view): columns for view, columns in VIEWS.items()}


def test_the_command_accepts_a_query_on_standard_input(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("SELECT name FROM customers"))
    main()
    assert capsys.readouterr().out == "accepted\n"


def test_the_command_ends_with_the_reason_for_a_rejected_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("DELETE FROM customers"))
    with pytest.raises(SystemExit) as ended:
        main()
    assert ended.value.code == "rejected: Only SELECT is allowed, also inside WITH."
