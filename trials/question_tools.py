import asyncio
from dataclasses import dataclass, field
from typing import Any
lazy from collections.abc import Awaitable, Callable

import psycopg
from claude_agent_sdk import SdkMcpTool, tool

from trials.query_rules import FUNCTIONS, OPERATORS, TYPES, VIEWS, rejection

DATABASE = (
    "host=127.0.0.1 port=15432 dbname=wholesaler user=reader password=reader"
    " connect_timeout=5"
)
QUERY_SECONDS = 10
ROW_LIMIT = 50
TEXT_LIMIT = 5000
HEADER_LIMIT = 4900
MAX_QUERIES = 8
MAX_FAILED_QUERIES = 3
LIST_VIEWS = """
SELECT 'reporting.' || relname AS view, obj_description(oid, 'pg_class') AS description
FROM pg_class WHERE relnamespace = 'reporting'::regnamespace ORDER BY relname
"""
DESCRIBE_VIEW = """
SELECT attname AS column, format_type(atttypid, atttypmod) AS type,
col_description(attrelid, attnum) AS description
FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 ORDER BY attnum
"""
ALLOWED = (
    f"Allowed views: {', '.join(sorted(VIEWS))}."
    f" Allowed functions: {', '.join(sorted(FUNCTIONS))}."
    f" Allowed operators: {' '.join(sorted(OPERATORS))}."
    f" Allowed types: {', '.join(sorted(TYPES))}."
)


class QueryFailedError(Exception):
    pass


@dataclass(frozen=True)
class Shown:
    text: str
    rows: int
    cut: bool


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[object, ...]]

    def shown(self) -> Shown:
        counts = range(min(len(self.rows), ROW_LIMIT), -1, -1)
        shown = map(self.first_rows, counts)
        return next(result for result in shown if len(result.text) <= TEXT_LIMIT)

    def first_rows(self, count: int) -> Shown:
        header = " | ".join(self.columns)[:HEADER_LIMIT]
        lines = [
            " | ".join("NULL" if value is None else str(value) for value in row)
            for row in self.rows[:count]
        ]
        cut = count < len(self.rows)
        note = f"Cut after {count} rows. There are more." if cut else f"{count} rows"
        return Shown("\n".join([header, *lines, note]), count, cut)


type RunSql = Callable[[str, tuple[str, ...]], Awaitable[Table]]


@dataclass(frozen=True)
class QueryRecord:
    sql: str
    rows: int = 0
    cut: bool = False
    error: str | None = None


async def run_on_database(sql: str, parameters: tuple[str, ...]) -> Table:
    try:
        async with (
            asyncio.timeout(QUERY_SECONDS),
            await psycopg.AsyncConnection.connect(DATABASE) as connection,
            connection.cursor(name="question") as cursor,
        ):
            await cursor.execute(sql.encode(), parameters or None)
            rows = await cursor.fetchmany(ROW_LIMIT + 1)
            columns = tuple(column.name for column in cursor.description or ())
            return Table(columns, rows)
    except TimeoutError as error:
        reason = f"the query took more than {QUERY_SECONDS} seconds"
        raise QueryFailedError(reason) from error
    except psycopg.Error as error:
        reason = error.diag.message_primary or "the database did not answer"
        raise QueryFailedError(reason) from error


def tool_result(text: str, *, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": failed}


@dataclass
class QuestionTools:
    run_sql: RunSql
    queries: list[QueryRecord] = field(default_factory=list[QueryRecord])
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)

    def queries_left(self) -> bool:
        failed = sum(query.error is not None for query in self.queries)
        return len(self.queries) < MAX_QUERIES and failed < MAX_FAILED_QUERIES

    async def answer_query(self, sql: str) -> dict[str, Any]:
        async with self.turn:
            if not self.queries_left():
                text = "No queries are left. Say that you could not answer, and why."
                return tool_result(text, failed=True)
            if reason := rejection(sql):
                self.queries.append(QueryRecord(sql, error=f"not allowed: {reason}"))
                return tool_result(f"Not allowed: {reason}. {ALLOWED}", failed=True)
            try:
                shown = (await self.run_sql(sql, ())).shown()
            except QueryFailedError as error:
                self.queries.append(QueryRecord(sql, error=str(error)))
                return tool_result(f"The query failed: {error}", failed=True)
            self.queries.append(QueryRecord(sql, shown.rows, shown.cut))
            return tool_result(shown.text)

    def as_list(self) -> list[SdkMcpTool[Any]]:
        @tool("list_tables", "List the views that can be read", {})
        async def list_tables(_arguments: dict[str, Any]) -> dict[str, Any]:
            views = await self.run_sql(LIST_VIEWS, ())
            return tool_result(views.shown().text)

        @tool("describe_table", "Describe the columns of one view", {"table": str})
        async def describe_table(arguments: dict[str, Any]) -> dict[str, Any]:
            if arguments["table"] not in VIEWS:
                return tool_result("There is no such view", failed=True)
            columns = await self.run_sql(DESCRIBE_VIEW, (arguments["table"],))
            return tool_result(columns.shown().text)

        @tool(
            "run_query",
            "Run one PostgreSQL SELECT statement. Write views with their schema."
            f" At most {ROW_LIMIT} rows are shown. Only some functions, operators"
            " and types are allowed, and an error names those that are not.",
            {"sql": str},
        )
        async def run_query(arguments: dict[str, Any]) -> dict[str, Any]:
            return await self.answer_query(arguments["sql"])

        return [list_tables, describe_table, run_query]
