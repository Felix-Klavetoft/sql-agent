import asyncio
import json
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any
lazy from collections.abc import Sequence

from claude_agent_sdk import SdkMcpTool, tool

from sql_agent.query_check import FUNCTIONS, TYPES
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Result
from sql_agent.service_client import NoServiceError, ServiceError, SqlService
lazy from sql_agent.query_runner import View, ViewName

MAX_QUERIES = 8
MAX_FAILED_QUERIES = 3
SHOWN_ROWS = 50
SHOWN_CHARACTERS = 5000
NOTE_CHARACTERS = 200
WORD_LIST = files("sql_agent").joinpath("word_list.md").read_text(encoding="utf-8")
NO_SUCH_VIEW = "There is no such view. list_tables gives their names."
NO_QUERIES_LEFT = (
    "No queries are left, so this one did not run."
    " Hand over no_answer and say what is missing."
)
RUN_QUERY = (
    "Run one PostgreSQL SELECT statement and get its rows. Each line has the number of"
    " the row and a JSON array of texts, and null is an empty value. Give each"
    f" calculated column a name of its own with AS. At most {SHOWN_ROWS} rows and"
    f" {SHOWN_CHARACTERS} characters are shown, so calculate totals in SQL."
    f" Only these functions are allowed: {', '.join(FUNCTIONS.names)}."
    f" Only these types are allowed: {', '.join(TYPES.names)}."
    " VALUES, LATERAL, WITH RECURSIVE and current_date are not allowed."
)

type Attempt = QueryRecord | ServiceError


def result_of(attempt: Attempt) -> Result | None:
    if isinstance(attempt, QueryRecord) and isinstance(attempt.answer, Result):
        return attempt.answer
    return None


def as_line(values: Sequence[str | None]) -> str:
    return json.dumps(values, ensure_ascii=False)


def header(result: Result) -> str:
    names = as_line([f"{column.name} {column.type}" for column in result.columns])
    return names[: SHOWN_CHARACTERS - NOTE_CHARACTERS]


def rows_that_fit(result: Result) -> list[str]:
    room = SHOWN_CHARACTERS - NOTE_CHARACTERS - len(header(result))
    lines: list[str] = []
    for number, row in enumerate(result.rows[:SHOWN_ROWS], start=1):
        line = f"{number} {as_line(row)}"
        room -= len(line) + 1
        if room < 0:
            break
        lines.append(line)
    return lines


def result_text(result: Result) -> str:
    lines = rows_that_fit(result)
    if result.cut or len(lines) < len(result.rows):
        note = f"Cut after {len(lines)} rows. There are more, so do not add these up."
    else:
        note = f"The whole result: {len(lines)} rows."
    return "\n".join([header(result), *lines, note])


def attempt_text(attempt: Attempt) -> str:
    if isinstance(attempt, ServiceError):
        return f"The query did not run. {attempt}"
    if isinstance(attempt.answer, Result):
        return result_text(attempt.answer)
    return f"The query has no result. {attempt.answer.message}"


def views_text(views: Sequence[ViewName]) -> str:
    lines = [f"- {view.name}: {view.description or ''}" for view in views]
    return "\n".join(["# Views", "", *lines, "", WORD_LIST])


def view_text(view: View) -> str:
    lines = [
        f"- {column.name} {column.type}: {column.description or ''}"
        for column in view.columns
    ]
    return "\n".join([f"{view.name}: {view.description or ''}", *lines])


def tool_result(text: str, *, failed: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": failed}


@dataclass
class QuestionTools:
    service: SqlService
    attempts: list[Attempt] = field(default_factory=list["Attempt"])
    went_past_the_limit: bool = False
    no_service: NoServiceError | None = None
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)

    def remember(self, error: ServiceError) -> None:
        if isinstance(error, NoServiceError):
            self.no_service = error

    def queries_left(self) -> int:
        failed = sum(result_of(attempt) is None for attempt in self.attempts)
        if failed >= MAX_FAILED_QUERIES:
            return 0
        return MAX_QUERIES - len(self.attempts)

    async def answer_query(self, sql: str) -> dict[str, Any]:
        async with self.turn:
            if not self.queries_left():
                self.went_past_the_limit = True
                return tool_result(NO_QUERIES_LEFT, failed=True)
            try:
                attempt = await self.service.run(sql)
            except ServiceError as error:
                self.remember(error)
                attempt = error
            self.attempts.append(attempt)
            text = (
                f"Query {len(self.attempts)}\n{attempt_text(attempt)}"
                f"\nQueries left: {self.queries_left()}."
            )
            return tool_result(text, failed=result_of(attempt) is None)

    async def list_views(self) -> dict[str, Any]:
        try:
            views = await self.service.views()
        except ServiceError as error:
            self.remember(error)
            return tool_result(str(error), failed=True)
        return tool_result(views_text(views))

    async def describe_view(self, name: str) -> dict[str, Any]:
        if not name.isidentifier():
            return tool_result(NO_SUCH_VIEW, failed=True)
        try:
            view = await self.service.view(name)
        except ServiceError as error:
            self.remember(error)
            return tool_result(str(error), failed=True)
        return tool_result(view_text(view))

    def as_list(self) -> list[SdkMcpTool[Any]]:
        @tool("list_tables", "List the views, with the word list to use", {})
        async def list_tables(_arguments: dict[str, Any]) -> dict[str, Any]:
            return await self.list_views()

        @tool("describe_table", "Describe the columns of one view", {"table": str})
        async def describe_table(arguments: dict[str, Any]) -> dict[str, Any]:
            return await self.describe_view(arguments["table"])

        @tool("run_query", RUN_QUERY, {"sql": str})
        async def run_query(arguments: dict[str, Any]) -> dict[str, Any]:
            return await self.answer_query(arguments["sql"])

        return [list_tables, describe_table, run_query]
