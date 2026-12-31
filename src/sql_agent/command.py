import argparse
import asyncio
import logging
import os
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from math import inf
from pathlib import Path
from typing import NamedTuple

import httpx2

from sql_agent.agent import QUESTION_SECONDS, RESERVED_USD, Asked, Model, Stopped, ask
from sql_agent.agent_program import (
    DEFAULT_MODEL,
    UnwantedToolsError,
    leave_out_late_answers,
)
from sql_agent.api_key import is_one_key
from sql_agent.saved_answers import SavedAnswer, SavedAnswersError, add_text
from sql_agent.screen import screen
from sql_agent.service_client import ServiceError, SqlService, http_client
from sql_agent.spending import DailyLimit, Ledger, NoRoomError, SpendingFileError
from sql_agent.stopping import run_until_stopped
from sql_agent.usage_log import QuestionLine, UsageLog, log_files
from sql_agent.users import (
    DEFAULT_USER,
    QUESTIONS_PER_DAY,
    USD_PER_DAY,
    USER_FORM,
    is_user_name,
)
from sql_agent.whole_lines import is_same_file

KEY_VARIABLE = "ANTHROPIC_API_KEY"
ADDRESS_VARIABLE = "ANTHROPIC_BASE_URL"
OWN_LEDGER = Path.home() / ".sql-agent" / "spending.jsonl"
MAX_QUESTION_CHARACTERS = 2000


class NotAskedError(Exception):
    pass


class Asking(NamedTuple):
    service: str
    user: str
    model: Model
    ledger: Ledger

    def within_daily_limits(self) -> Asking:
        daily = DailyLimit(self.user, QUESTIONS_PER_DAY, USD_PER_DAY)
        return self._replace(ledger=replace(self.ledger, daily=daily))


def question(text: str) -> str:
    if not text.strip():
        message = "the question is empty"
        raise argparse.ArgumentTypeError(message)
    try:
        text.encode()
    except UnicodeEncodeError:
        message = "the question is not in UTF-8. Save or type it as UTF-8"
        raise argparse.ArgumentTypeError(message) from None
    if len(text) > MAX_QUESTION_CHARACTERS:
        message = f"write a question of at most {MAX_QUESTION_CHARACTERS} characters"
        raise argparse.ArgumentTypeError(message)
    return text


def user(text: str) -> str:
    if not is_user_name(text):
        raise argparse.ArgumentTypeError(USER_FORM)
    return text


def dollars(text: str) -> float:
    amount = float(text)
    if not 0 <= amount < inf:
        message = "write an amount in dollars, such as 5"
        raise argparse.ArgumentTypeError(message)
    return amount


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sql-agent",
        description="Answer a question about the wholesaler from its database."
        f" The key to the model's API is read from {KEY_VARIABLE}.",
    )
    parser.add_argument("question", type=question)
    add_options(parser)
    parser.add_argument(
        "--user",
        type=user,
        default=DEFAULT_USER,
        help="who asks, for the limits of each user (default: %(default)s)",
    )
    parser.add_argument(
        "--save",
        type=Path,
        metavar="FILE",
        help="add the question, the answer and the rows to this file, which"
        " sql-agent-page --saved can show (default: nothing is saved)",
    )
    return parser.parse_args()


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--service",
        default="http://127.0.0.1:8000",
        help="the address of the SQL service (default: %(default)s)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="the model to use (default: %(default)s)",
    )
    parser.add_argument(
        "--spending",
        type=Path,
        help=f"an existing file that lists what has been spent (default: {OWN_LEDGER})",
    )
    parser.add_argument(
        "--limit",
        type=dollars,
        default=5.0,
        help="the most that everything in that file may cost, in dollars"
        " (default: %(default)s)",
    )


def model_access() -> dict[str, str]:
    key = os.environ.get(KEY_VARIABLE, "").strip()
    if not key:
        sys.exit(f"{KEY_VARIABLE} is not set.")
    if not is_one_key(key):
        sys.exit(
            f"{KEY_VARIABLE} has to hold one key and nothing else."
            " Copy the whole key again.",
        )
    access = {
        KEY_VARIABLE: key,
        "API_TIMEOUT_MS": f"{QUESTION_SECONDS * 1000:.0f}",
        "CLAUDE_CODE_MAX_RETRIES": "2",
    }
    if address := os.environ.get(ADDRESS_VARIABLE):
        access[ADDRESS_VARIABLE] = address
    return access


def other_use(path: Path, *lists: Path) -> str | None:
    if any(is_same_file(path, one) for one in lists):
        return f"{path} is also the spending list. Name another file."
    if any(is_same_file(path, one) for one in log_files()):
        return f"{path} is also a usage log. Name another file."
    return None


def open_ledger(
    chosen: Path | None,
    limit_usd: float,
    purpose: str = "question",
) -> Ledger:
    if chosen is None:
        try:
            OWN_LEDGER.parent.mkdir(mode=0o700, exist_ok=True)
            OWN_LEDGER.touch(mode=0o600)
            for path, rights in ((OWN_LEDGER.parent, 0o700), (OWN_LEDGER, 0o600)):
                if path.stat().st_mode & 0o077:
                    path.chmod(rights)
        except OSError as error:
            sys.exit(
                f"{error.filename} cannot be used: {error.strerror}."
                " Name another list with --spending.",
            )
    elif not chosen.is_file():
        sys.exit(f"There is no file {chosen}. Create an empty one to start a new list.")
    elif problem := other_use(chosen):
        sys.exit(problem)
    return Ledger(chosen or OWN_LEDGER, purpose, limit_usd)


async def ask_and_log(question: str, asking: Asking) -> Asked:
    asyncio.get_running_loop().set_exception_handler(leave_out_late_answers)
    log = UsageLog("questions")
    started_at = datetime.now(UTC)
    start = time.perf_counter()
    try:
        async with http_client(asking.service, asking.user) as http:
            service = SqlService(http)
            await service.views()
            asked = await ask(question, service, asking.ledger, asking.model)
    except (ServiceError, httpx2.InvalidURL) as error:
        message = f"{asking.service}: {error}"
        raise NotAskedError(message) from None
    except (NoRoomError, SpendingFileError) as error:
        raise NotAskedError(str(error)) from None
    except UnwantedToolsError, asyncio.CancelledError:
        log.write(usage_line(None, asking, started_at, start))
        raise
    log.write(usage_line(asked, asking, started_at, start))
    return asked


def spent_so_far(ledger: Ledger, already_named: float = 0) -> str:
    spent, reserved = ledger.totals()
    text = f"Spent so far: ${spent:.4f} of ${ledger.limit_usd:.2f}."
    if reserved > already_named:
        text += (
            f" Another ${reserved - already_named:.2f} is reserved for questions that"
            " are still running or whose cost is not known."
        )
    return text


def own_cost(usd: float | None) -> str:
    if usd is None:
        return f"The cost is not known, so ${RESERVED_USD:.2f} is counted."
    source = ", by the SDK's own estimate" if usd else ""
    return f"Cost: ${usd:.4f}{source}."


def cost(asked: Asked, ledger: Ledger) -> str:
    own = own_cost(asked.usd)
    if asked.unlisted:
        own += f" It is not in the list of what has been spent. {asked.unlisted}"
    is_reserved = asked.usd is None or asked.unlisted
    try:
        spent = spent_so_far(ledger, RESERVED_USD if is_reserved else 0)
    except SpendingFileError as error:
        return f"{own} {error}\n"
    if asked.unlisted:
        own += f" The list has ${RESERVED_USD:.2f} in its place."
    return f"{own} {spent}\n"


def show(text: str) -> str | None:
    not_shown = "The answer cannot be written to the output"
    if sys.stdout is None:
        return f"{not_shown}: it is closed.\n\n{text}"
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except UnicodeEncodeError as error:
        return f"{not_shown}: it is in {error.encoding}.\n\n{text}"
    except OSError as error:
        with Path(os.devnull).open("w") as nowhere:
            os.dup2(nowhere.fileno(), sys.stdout.fileno())
        if not isinstance(error, BrokenPipeError):
            return f"{not_shown}: {error.strerror}.\n\n{text}"
    return None


def save(path: Path, answer: SavedAnswer) -> str | None:
    try:
        add_text(path, answer.as_line())
    except SavedAnswersError as error:
        return f"The answer is not saved. {error}"
    return None


def usage_line(
    asked: Asked | None,
    asking: Asking,
    started_at: datetime,
    start: float,
) -> QuestionLine:
    line = QuestionLine(
        time=started_at,
        user=asking.user,
        model=asking.model.name,
        milliseconds=round((time.perf_counter() - start) * 1000),
        outcome="stopped",
    )
    if asked is None:
        return line
    outcome = asked.outcome
    return line.model_copy(
        update={
            "queries": len(asked.attempts),
            "input_tokens": asked.tokens and asked.tokens.read,
            "output_tokens": asked.tokens and asked.tokens.written,
            "usd": asked.usd,
            "outcome": "stopped"
            if isinstance(outcome, Stopped)
            else outcome.message.outcome,
        },
    )


def main(*, scripted: bool = False) -> None:
    logging.getLogger("claude_agent_sdk").setLevel(logging.ERROR)
    given = arguments()
    asking = Asking(
        service=given.service,
        user=given.user,
        model=Model(given.model, model_access()),
        ledger=open_ledger(given.spending, given.limit),
    ).within_daily_limits()
    if given.save and (
        problem := other_use(given.save, asking.ledger.path, OWN_LEDGER)
    ):
        sys.exit(problem)
    asked_at = datetime.now(UTC)
    try:
        if given.save:
            add_text(given.save, "")
        asked = run_until_stopped(ask_and_log(given.question, asking))
        not_saved = None
        if given.save:
            model = None if scripted else given.model
            answer = SavedAnswer.of(asked, given.question, asked_at, model)
            not_saved = save(given.save, answer)
        text = f"{screen(asked, given.service)}\n{cost(asked, asking.ledger)}"
        if problems := [*filter(None, (not_saved, show(text)))]:
            sys.exit("\n".join(problems))
    except (NotAskedError, UnwantedToolsError, SavedAnswersError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(f"Stopped. A question that was sent counts as ${RESERVED_USD:.2f}.")
    if isinstance(asked.outcome, Stopped):
        sys.exit(1)


if __name__ == "__main__":
    main()
