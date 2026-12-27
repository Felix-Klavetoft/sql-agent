import time
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated
lazy from collections.abc import Awaitable, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sql_agent.incoming import OWN_HOSTS, LimitedBody, is_asked_for_as
from sql_agent.query_check import (
    MAX_CHARACTERS,
    VIEWS,
    QueryRejectedError,
    check_query,
)
from sql_agent.query_record import QueryRecord, RecordStore
from sql_agent.query_runner import (
    Failure,
    Limits,
    NotRunError,
    QueryRunner,
    Result,
    View,
    ViewName,
)
from sql_agent.usage_log import QueryLine, UsageLog, without_values
from sql_agent.users import (
    DEFAULT_USER,
    QUERIES_PER_HOUR,
    USER_FORM,
    USER_HEADER,
    QueryCount,
    TooManyQueriesError,
    is_user_name,
)

HOSTS = OWN_HOSTS | {"service"}
MAX_BODY_BYTES = 100_000
OTHER_HOST = (
    "The SQL service answers only when it is asked for as 127.0.0.1, localhost, [::1]"
    " or service."
)
NO_SQL = (
    'Send the query as JSON in the field "sql",'
    f" with at most {MAX_CHARACTERS} characters of SQL."
)
NO_VIEW = f"There is no such view. The views are: {', '.join(VIEWS)}."
NO_RECORD = "There is no such record. A record is kept for an hour at most."


class Query(BaseModel):
    sql: str = Field(max_length=MAX_CHARACTERS)


async def check_and_run(
    sql: str,
    runner: QueryRunner,
) -> Result | Failure | NotRunError:
    try:
        query = check_query(sql)
    except QueryRejectedError as error:
        return Failure(outcome="rejected", message=str(error))
    try:
        return await runner.run(query)
    except NotRunError as error:
        return error


def user_name(
    name: Annotated[str, Header(alias=USER_HEADER)] = DEFAULT_USER,
) -> str:
    if not is_user_name(name):
        raise HTTPException(422, USER_FORM)
    return name


def usage_line(
    sql: str,
    user: str,
    started_at: datetime,
    milliseconds: int,
    answer: Result | Failure | NotRunError,
) -> QueryLine:
    return QueryLine(
        time=started_at,
        user=user,
        query=without_values(sql),
        milliseconds=milliseconds,
        rows=len(answer.rows) if isinstance(answer, Result) else None,
        outcome="not_run" if isinstance(answer, NotRunError) else answer.outcome,
        sqlstate=answer.sqlstate if isinstance(answer, Failure) else None,
    )


async def not_run(_request: Request, error: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=503)


async def too_many_queries(_request: Request, error: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=429)


async def only_own_hosts(
    request: Request,
    answer: Callable[[Request], Awaitable[Response]],
) -> Response:
    if is_asked_for_as(HOSTS, request.headers.get("host")):
        return await answer(request)
    return JSONResponse({"detail": OTHER_HOST}, HTTPStatus.FORBIDDEN)


async def not_a_query(_request: Request, _error: Exception) -> JSONResponse:
    return JSONResponse({"detail": NO_SQL}, status_code=422)


def create_app(
    limits: Limits | None = None,
    queries_per_hour: int = QUERIES_PER_HOUR,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_exception_handler(NotRunError, not_run)
    app.add_exception_handler(TooManyQueriesError, too_many_queries)
    app.add_exception_handler(RequestValidationError, not_a_query)
    app.add_exception_handler(HTTPStatus.BAD_REQUEST, not_a_query)
    app.add_middleware(
        LimitedBody,
        max_bytes=MAX_BODY_BYTES,
        refusal=JSONResponse({"detail": NO_SQL}, HTTPStatus.CONTENT_TOO_LARGE),
    )
    app.middleware("http")(only_own_hosts)
    runner = QueryRunner(limits or Limits())
    records = RecordStore()
    count = QueryCount(queries_per_hour)
    log = UsageLog("queries")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/views")
    async def list_views() -> list[ViewName]:
        return [
            ViewName(name=view.name, description=view.description)
            for view in await runner.views()
        ]

    @app.get("/views/{name}")
    async def describe_view(name: str) -> View:
        for view in await runner.views():
            if view.name == name:
                return view
        raise HTTPException(404, NO_VIEW)

    @app.post("/queries")
    async def run_query(
        query: Query,
        user: Annotated[str, Depends(user_name)],
    ) -> QueryRecord:
        count.add(user)
        started_at = datetime.now(UTC)
        start = time.perf_counter()
        answer = await check_and_run(query.sql, runner)
        milliseconds = round((time.perf_counter() - start) * 1000)
        log.write(usage_line(query.sql, user, started_at, milliseconds, answer))
        if isinstance(answer, NotRunError):
            raise answer
        record = QueryRecord(
            sql=query.sql,
            started_at=started_at,
            milliseconds=milliseconds,
            answer=answer,
        )
        records.add(record)
        return record

    @app.get("/queries/{record_id}")
    async def read_record(record_id: str) -> QueryRecord:
        if record := records.get(record_id):
            return record
        raise HTTPException(404, NO_RECORD)

    return app


app = create_app()
