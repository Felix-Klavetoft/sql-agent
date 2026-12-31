import argparse
import asyncio
import errno
import logging
import re
import socket
import sys
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from importlib.resources import files
from pathlib import Path
from secrets import token_urlsafe
from string.templatelib import Template
from time import monotonic
from typing import NamedTuple
from urllib.parse import parse_qs
lazy from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.exceptions import HTTPException

from sql_agent.agent import Asked, Model
from sql_agent.agent_program import UnwantedToolsError
from sql_agent.command import (
    KEY_VARIABLE,
    MAX_QUESTION_CHARACTERS,
    Asking,
    NotAskedError,
    add_options,
    ask_and_log,
    cost,
    model_access,
    open_ledger,
    own_cost,
    question,
    spent_so_far,
    user,
)
from sql_agent.incoming import OWN_HOSTS, is_asked_for_as
from sql_agent.markup import as_html
from sql_agent.page import (
    Typed,
    answered,
    ask_form,
    document,
    message,
    saved_list,
    saved_note,
    working,
)
from sql_agent.saved_answers import SavedAnswer, SavedAnswersError, read_answers
from sql_agent.spending import Ledger, SpendingFileError
from sql_agent.stopping import let_a_closed_terminal_end_the_program
lazy from sql_agent.markup import Part

LAST_PORT = 65_535
SAVED_NUMBER = re.compile(r"\d{1,9}")
READING = frozenset({"GET", "HEAD"})
MAX_FORM_BYTES = 40_000
KEPT_QUESTIONS = 10
KEPT_SECONDS = 3600
WAITED = "Seconds-Waited"
HAS_EVERY_ROW = "has every row that the SQL service gave, with each text in full."
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self';"
        " connect-src 'self'; form-action 'self'; base-uri 'none';"
        " frame-ancestors 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
FILES = {
    "page.css": "text/css",
    "page.js": "text/javascript",
    "icon.svg": "image/svg+xml",
}

logger = logging.getLogger(__name__)

type Ask = Callable[[Typed], Awaitable[Reply]]
type Ending = AnswerAsText | Part
type Kept = tuple[Typed, float, asyncio.Task[Ending]]


class Reply(NamedTuple):
    asked: Asked
    cost: str
    model: str


class AnswerAsText(NamedTuple):
    line: bytes
    html: bytes


class FormError(Exception):
    def __init__(self, status: HTTPStatus, problem: str, typed: Typed) -> None:
        super().__init__(problem)
        self.status = status
        self.problem = problem
        self.typed = typed


def html(
    title: str,
    content: Part,
    status: HTTPStatus = HTTPStatus.OK,
) -> HTMLResponse:
    return HTMLResponse(document(title, content), status)


def refusal(request: Request) -> str | None:
    host = request.headers.get("host", "")
    if not is_asked_for_as(OWN_HOSTS, host):
        return (
            "This page answers only on this computer, at 127.0.0.1, localhost or [::1]."
        )
    if request.method in READING:
        return None
    if request.headers.get("origin") != f"http://{host}":
        return "This did not come from this page, so nothing was asked."
    return None


async def guard(
    request: Request,
    answer: Callable[[Request], Awaitable[Response]],
) -> Response:
    reason = refusal(request)
    response = (
        html(
            "Not asked",
            message("not-asked", "Not asked", reason),
            HTTPStatus.FORBIDDEN,
        )
        if reason
        else await answer(request)
    )
    response.headers.update(HEADERS)
    return response


def not_found_page() -> HTMLResponse:
    text = (
        f"There is no such page. The last {KEPT_QUESTIONS} answers are kept, for an"
        " hour at most, and only while the program runs."
    )
    back = t'<a href="/">Go to the start</a>'
    content = message("not-asked", "Not found", text, back)
    return html("Not found", content, HTTPStatus.NOT_FOUND)


def not_found(_request: Request, _error: Exception) -> HTMLResponse:
    return not_found_page()


def page_file(name: str, kind: str) -> Callable[[], Response]:
    content = files("sql_agent").joinpath("page_files", name).read_bytes()

    def send() -> Response:
        return Response(content, media_type=kind)

    return send


def not_allowed(_request: Request, error: Exception) -> HTMLResponse:
    back = t'<a href="/">Go to the start</a>'
    content = message("not-asked", "Not a page", "There is nothing to show here.", back)
    response = html("Not a page", content, HTTPStatus.METHOD_NOT_ALLOWED)
    if isinstance(error, HTTPException):
        response.headers.update(error.headers or {})
    return response


def new_app(shutdown: Callable[[], Awaitable[None]] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        yield
        if shutdown:
            await shutdown()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.middleware("http")(guard)
    app.add_exception_handler(HTTPStatus.NOT_FOUND, not_found)
    app.add_exception_handler(HTTPStatus.METHOD_NOT_ALLOWED, not_allowed)
    for name, kind in FILES.items():
        app.get(f"/{name}")(page_file(name, kind))
    return app


def saved_app(answers: Sequence[SavedAnswer]) -> FastAPI:
    app = new_app()

    @app.get("/")
    def first() -> HTMLResponse:
        return show(1)

    @app.get("/saved/{number}")
    def saved(number: str) -> HTMLResponse:
        return show(int(number) if SAVED_NUMBER.fullmatch(number) else 0)

    def show(number: int) -> HTMLResponse:
        if not 1 <= number <= len(answers):
            return not_found_page()
        saved = answers[number - 1]
        result = answered(
            saved.question,
            saved.asked(),
            "Nothing was paid." if saved.scripted else own_cost(saved.usd),
            t"The file that --saved names {HAS_EVERY_ROW}",
            saved_note(saved),
        )
        return html(saved.question, [saved_list(answers, number), result])

    return app


async def typed_in(request: Request) -> Typed:
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_FORM_BYTES:
            too_long = "The question is too long."
            raise FormError(HTTPStatus.CONTENT_TOO_LARGE, too_long, Typed())
    fields = parse_qs(body.decode("latin-1"), keep_blank_values=True)
    text = fields.get("question", [""])[0].replace("\r\n", "\n")
    typed = Typed(text, fields.get("user", [""])[0])
    try:
        return Typed(question(typed.question), user(typed.user))
    except argparse.ArgumentTypeError as error:
        problem = str(error).rstrip(".")
        problem = f"{problem[:1].upper()}{problem[1:]}."
        raise FormError(HTTPStatus.UNPROCESSABLE_CONTENT, problem, typed) from None


@dataclass
class Questions:
    ask: Ask
    kept: dict[str, Kept] = field(default_factory=dict[str, "Kept"])

    def start(self, typed: Typed) -> str:
        if any(not task.done() for _, _, task in self.kept.values()):
            problem = (
                "The page answers one question at a time. Wait for the one that is"
                " running, and ask again."
            )
            raise FormError(HTTPStatus.CONFLICT, problem, typed)
        name = token_urlsafe()
        task = asyncio.ensure_future(ending(self.ask, typed, whole_address(name)))
        self.kept[name] = typed, monotonic(), task
        while len(self.kept) > KEPT_QUESTIONS:
            del self.kept[next(iter(self.kept))]
        asyncio.get_running_loop().call_later(KEPT_SECONDS, self.kept.pop, name, None)
        return name

    def whole(self, name: str) -> bytes | None:
        _, _, task = self.kept.get(name, (None, None, None))
        end = task.result() if task and task.done() else None
        return end.line if isinstance(end, AnswerAsText) else None

    async def stop(self) -> None:
        for _, _, task in self.kept.values():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task


def whole_address(name: str) -> str:
    return f"/questions/{name}/whole"


def as_text(
    typed: Typed,
    asked_at: datetime,
    reply: Reply,
    whole: str,
) -> AnswerAsText:
    asked, cost, model = reply
    line = SavedAnswer.of(asked, typed.question, asked_at, model).as_line()
    rest = t'<a href="{whole}">The whole answer as JSON</a> {HAS_EVERY_ROW}'
    html = as_html(answered(typed.question, asked, cost, rest))
    return AnswerAsText(line.encode(), html.encode())


async def ending(ask: Ask, typed: Typed, whole: str) -> Ending:
    asked_at = datetime.now(UTC)
    try:
        reply = await ask(typed)
        return await asyncio.to_thread(as_text, typed, asked_at, reply, whole)
    except NotAskedError as error:
        return message("not-asked", "Not asked", str(error))
    except UnwantedToolsError as error:
        return message("stopped", "Stopped without an answer", str(error))
    except Exception:
        logger.exception("the question could not be answered")
        text = "The program failed. Its log says why, in the terminal where it runs."
        return message("stopped", "Stopped without an answer", text)


def ended(end: Ending) -> Part:
    return Template(end.html.decode()) if isinstance(end, AnswerAsText) else end


def as_json(line: bytes | None) -> Response:
    if line is None:
        return not_found_page()
    return Response(line, media_type="application/json")


def form_with_spending(ledger: Ledger, typed: Typed, problem: str = "") -> Part:
    try:
        spent = spent_so_far(ledger)
    except SpendingFileError as error:
        spent = str(error)
    return ask_form(typed, spent, MAX_QUESTION_CHARACTERS, problem)


def live_app(ask: Ask, ledger: Ledger) -> FastAPI:
    questions = Questions(ask)
    app = new_app(questions.stop)
    form = partial(form_with_spending, ledger)

    def not_accepted(_request: Request, error: Exception) -> HTMLResponse:
        if not isinstance(error, FormError):
            raise error
        return html("sql-agent", form(error.typed, error.problem), error.status)

    app.add_exception_handler(FormError, not_accepted)

    @app.get("/")
    def start() -> HTMLResponse:
        return html("sql-agent", form(Typed()))

    @app.post("/questions")
    async def ask_it(request: Request) -> RedirectResponse:
        name = questions.start(await typed_in(request))
        return RedirectResponse(f"/questions/{name}", HTTPStatus.SEE_OTHER)

    @app.get("/questions/{name}")
    async def show(name: str) -> HTMLResponse:
        if name not in questions.kept:
            return not_found_page()
        typed, started, task = questions.kept[name]
        if not task.done():
            content = working(typed.question)
            response = html("Working on it", content, HTTPStatus.ACCEPTED)
            response.headers[WAITED] = f"{monotonic() - started:.0f}"
            return response
        return html(typed.question, [form(typed), ended(task.result())])

    @app.get("/questions/{name}/whole")
    async def show_whole(name: str) -> Response:
        return as_json(questions.whole(name))

    return app


def port(text: str) -> int:
    number = int(text)
    if not 0 <= number <= LAST_PORT:
        message = f"a port is a number from 0 to {LAST_PORT}"
        raise argparse.ArgumentTypeError(message)
    return number


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sql-agent-page",
        allow_abbrev=False,
        description="Show the page where questions are asked, on this computer only."
        f" The key to the model's API is read from {KEY_VARIABLE}, and is not needed"
        " with --saved.",
    )
    parser.add_argument(
        "--saved",
        type=Path,
        metavar="FILE",
        help="show the answers that sql-agent --save put in this file. This needs no"
        " key, no database and no SQL service, and asks nothing",
    )
    add_options(parser)
    parser.add_argument(
        "--port",
        type=port,
        default=8080,
        help="the port of the page (default: %(default)s)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="the address to listen on (default: %(default)s). The page has no"
        " sign-in, so name another one only inside a closed container",
    )
    return parser.parse_args()


def asker(given: argparse.Namespace, ledger: Ledger) -> Ask:
    model = Model(given.model, model_access())

    async def ask(typed: Typed) -> Reply:
        asking = Asking(given.service, typed.user, model, ledger).within_daily_limits()
        asked = await ask_and_log(typed.question, asking)
        text = f"{cost(asked, ledger)}Asked with the model {model.name}."
        return Reply(asked, text, model.name)

    return ask


def app_for(given: argparse.Namespace) -> FastAPI:
    if given.saved:
        try:
            return saved_app(read_answers(given.saved))
        except SavedAnswersError as error:
            sys.exit(str(error))
    ledger = open_ledger(given.spending, given.limit)
    return live_app(asker(given, ledger), ledger)


def listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OSError as error:
        reason = str(error.strerror).partition(" (")[0]
        is_the_port = error.errno in {errno.EADDRINUSE, errno.EACCES}
        change = "port with --port" if is_the_port else "address with --host"
        sys.exit(
            f"The page cannot use port {port} at {host}: {reason}."
            f" Name another {change}.",
        )


def main() -> None:
    logging.getLogger("claude_agent_sdk").setLevel(logging.ERROR)
    given = arguments()
    config = uvicorn.Config(
        app_for(given),
        log_level="warning",
        proxy_headers=False,
        server_header=False,
    )
    host = f"[{given.host}]" if ":" in given.host else given.host
    let_a_closed_terminal_end_the_program()
    with listen(given.host, given.port) as listener:
        in_use = listener.getsockname()[1]
        sys.stdout.write(
            f"The page is at http://{host}:{in_use}\n"
            if host in OWN_HOSTS
            else f"The page listens on port {in_use} of {host}. It answers only when it"
            " is asked for as 127.0.0.1, localhost or [::1].\n",
        )
        sys.stdout.write("Stop it with Ctrl+C.\n")
        sys.stdout.flush()
        with suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
