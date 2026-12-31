import asyncio
import logging
from contextlib import suppress
from itertools import groupby
from operator import itemgetter
from types import MappingProxyType
from typing import Literal, NamedTuple

import psycopg
from psycopg import postgres
from psycopg.adapt import AdaptersMap
from psycopg.types.string import TextLoader
from pydantic import BaseModel, ConfigDict
from pydantic_core import to_json

from sql_agent.query_check import VIEWS, CheckedQuery

DATABASE = "wholesaler"
ROLE = "agent_reader"
CONNECT_SECONDS = 5
SECONDS_UNTIL_POSTGRESQL_STOPS_IT_TOO = 2
SECONDS_TO_SEND_A_CANCEL = 2
SECONDS_TO_END_AFTER_A_CANCEL = 1
GIVE_UP_ON_A_SILENT_CONNECTION = (
    "keepalives_idle=10 keepalives_interval=5 keepalives_count=3 tcp_user_timeout=25000"
)
START_THAT_POSTGRESQL_CAN_LOG = 100
DECLARE = "DECLARE result NO SCROLL CURSOR FOR ".ljust(START_THAT_POSTGRESQL_CAN_LOG)
SAME_TEXTS_EVERYWHERE = b"SET DateStyle TO ISO, MDY; SET TimeZone TO UTC"
DESCRIBE_VIEWS = CheckedQuery("""
SELECT relname, obj_description(pg_class.oid, 'pg_class'),
    attname, typname, col_description(pg_class.oid, attnum)
FROM pg_class
JOIN pg_attribute ON attrelid = pg_class.oid
JOIN pg_type ON pg_type.oid = atttypid
WHERE relnamespace = 'reporting'::regnamespace AND attnum > 0
ORDER BY relname, attnum
""")
OUT_OF_TIME = "The query took too long, so there is no result."
CONNECTION_LOST = "The database ended the connection."
OTHER_ERROR = "PostgreSQL could not run the query."
ERRORS = MappingProxyType(
    {
        "21000": "A subquery used as a value gave more than one row.",
        "22": "A value does not fit the calculation, the type or the format.",
        "22003": "A number is too large for its type.",
        "22007": "A text is not a valid date or time.",
        "22008": "A date or time is out of range.",
        "22012": "The query divides by zero. nullif(x, 0) avoids it.",
        "22P02": "A text cannot be read as the type that the query needs.",
        "42": "PostgreSQL does not accept how the query is written.",
        "42702": (
            "A column name can mean more than one column."
            " Put the view's name or alias before it."
        ),
        "42725": "It is not clear which function or operator is meant. Add a cast.",
        "42803": (
            "A column has to be in GROUP BY or inside an aggregate such as sum,"
            " or an aggregate stands where none is allowed."
        ),
        "42804": "The types do not match. Add a cast.",
        "42883": "No function or operator takes values of these types. Add a cast.",
        "42P10": "ORDER BY, GROUP BY or DISTINCT names something not valid there.",
        "53200": "The query needs more memory than it may use.",
        "53400": "The query needs more temporary disk space than it may use.",
        "54": "The query or one of its values is too large.",
        "57": "The database stopped the query.",
    },
)

NUMBER_TYPES = frozenset({"int2", "int4", "int8", "numeric", "float4", "float8"})

logger = logging.getLogger(__name__)

type Row = tuple[str | None, ...]


class Limits(NamedTuple):
    seconds: float = 10
    rows: int = 1_000
    bytes: int = 1_000_000
    connections: int = 4
    seconds_in_line: float = 5


class Answer(BaseModel):
    model_config = ConfigDict(frozen=True)


class Column(Answer):
    name: str
    type: str

    @property
    def is_number(self) -> bool:
        return self.type.partition("(")[0] in NUMBER_TYPES


class Result(Answer):
    outcome: Literal["succeeded"] = "succeeded"
    columns: tuple[Column, ...]
    rows: tuple[Row, ...]
    cut: bool


class Failure(Answer):
    outcome: Literal["rejected", "failed", "timed_out"]
    message: str
    sqlstate: str | None = None


class ViewColumn(Column):
    description: str | None


class ViewName(Answer):
    name: str
    description: str | None


class View(ViewName):
    columns: tuple[ViewColumn, ...]


class NotRunError(Exception):
    pass


def text_only() -> AdaptersMap:
    adapters = AdaptersMap(types=postgres.types)
    adapters.register_loader(0, TextLoader)
    return adapters


TIMED_OUT = Failure(outcome="timed_out", message=OUT_OF_TIME)


def failure_of(error: psycopg.Error) -> Failure:
    state = error.sqlstate
    if isinstance(error, psycopg.errors.QueryCanceled):
        return Failure(outcome="timed_out", message=OUT_OF_TIME, sqlstate=state)
    if state is None:
        return Failure(outcome="failed", message=CONNECTION_LOST)
    message = ERRORS.get(state) or ERRORS.get(state[:2]) or OTHER_ERROR
    if position := error.diag.statement_position:
        message += f" See character {int(position) - len(DECLARE)}."
    return Failure(outcome="failed", message=message, sqlstate=state)


class QueryRunner:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.free_connections = asyncio.Semaphore(limits.connections)
        self.unfinished: set[asyncio.Task[Result | Failure]] = set()

    async def views(self) -> tuple[View, ...]:
        answer = await self.run(DESCRIBE_VIEWS)
        if isinstance(answer, Failure):
            message = "The database did not describe its views."
            raise NotRunError(message)
        return tuple(
            View.model_validate(
                {
                    "name": view,
                    "description": description,
                    "columns": [
                        {"name": name, "type": type_name, "description": text}
                        for _, _, name, type_name, text in columns
                        if name in VIEWS[view]
                    ],
                },
            )
            for (view, description), columns in groupby(answer.rows, itemgetter(0, 1))
            if view in VIEWS
        )

    async def run(self, query: CheckedQuery) -> Result | Failure:
        await self.take_a_connection()
        try:
            connection = await self.connect()
        except BaseException:
            self.free_connections.release()
            raise
        stop = asyncio.Event()
        work = asyncio.create_task(self.work(connection, query, stop))
        self.unfinished.add(work)
        work.add_done_callback(self.unfinished.discard)
        try:
            await asyncio.wait({work}, timeout=self.limits.seconds)
        finally:
            stop.set()
            if not work.done():
                with suppress(psycopg.Error):
                    await connection.cancel_safe(timeout=SECONDS_TO_SEND_A_CANCEL)
        await asyncio.wait({work}, timeout=SECONDS_TO_END_AFTER_A_CANCEL)
        return work.result() if work.done() else TIMED_OUT

    async def work(
        self,
        connection: psycopg.AsyncConnection,
        query: CheckedQuery,
        stop: asyncio.Event,
    ) -> Result | Failure:
        try:
            return await self.read(connection, query, stop)
        except psycopg.Error as error:
            return failure_of(error)
        finally:
            await connection.close()
            self.free_connections.release()

    async def read(
        self,
        connection: psycopg.AsyncConnection,
        query: CheckedQuery,
        stop: asyncio.Event,
    ) -> Result | Failure:
        await connection.execute(SAME_TEXTS_EVERYWHERE)
        cursor = await connection.execute(f"{DECLARE}{query}".encode(), prepare=True)
        rows: list[Row] = []
        size = len("[")
        cut = False
        while not stop.is_set():
            await cursor.execute(b"FETCH result")
            row = await cursor.fetchone()
            if row is None:
                break
            size += len(to_json(row)) + len(",")
            if len(rows) == self.limits.rows or size > self.limits.bytes:
                cut = True
                break
            rows.append(row)
        else:
            return TIMED_OUT
        columns = tuple(
            Column(name=column.name, type=column.type_display)
            for column in cursor.description or ()
        )
        return Result(columns=columns, rows=tuple(rows), cut=cut)

    async def take_a_connection(self) -> None:
        try:
            async with asyncio.timeout(self.limits.seconds_in_line):
                await self.free_connections.acquire()
        except TimeoutError:
            message = "Too many queries run at once. Try again."
            raise NotRunError(message) from None

    async def connect(self) -> psycopg.AsyncConnection:
        stop = self.limits.seconds + SECONDS_UNTIL_POSTGRESQL_STOPS_IT_TOO
        settings = {
            "statement_timeout": f"{stop * 1000:.0f}",
            "client_connection_check_interval": "1000",
            "cursor_tuple_fraction": "1",
        }
        try:
            connection = await psycopg.AsyncConnection.connect(
                GIVE_UP_ON_A_SILENT_CONNECTION,
                dbname=DATABASE,
                user=ROLE,
                client_encoding="UTF8",
                connect_timeout=CONNECT_SECONDS,
                options=" ".join(f"-c {name}={settings[name]}" for name in settings),
                context=text_only(),
            )
        except (psycopg.Error, UnicodeError) as error:
            logger.warning("no connection to the database: %s", error)
            message = "The database cannot be reached."
            raise NotRunError(message) from None
        await connection.set_read_only(True)
        return connection
