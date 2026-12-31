import argparse
import asyncio
import logging
import sys
from collections import Counter
from itertools import chain
from pathlib import Path

import httpx2

from evaluation.paid_work import NotMeasuredError, with_notes
from evaluation.questions import QUESTIONS, Set, questions_in
from evaluation.results import Job, Method, ResultsFile
from evaluation.runner import Evaluation
from evaluation.saved_file import SavedFileError
from evaluation.setup import NoCommitError, setup_of
from sql_agent.agent import RESERVED_USD, Model
from sql_agent.agent_program import (
    DEFAULT_MODEL,
    UnwantedToolsError,
    leave_out_late_answers,
)
from sql_agent.command import (
    OWN_LEDGER,
    dollars,
    model_access,
    open_ledger,
    other_use,
)
from sql_agent.service_client import ServiceError, SqlService, http_client
from sql_agent.spending import NoRoomError, SpendingFileError
from sql_agent.stopping import run_until_stopped
lazy from evaluation.questions import Question
lazy from evaluation.results import Run, Setup
lazy from sql_agent.spending import Ledger

MOST_AT_ONCE = 4


def chosen(name: str) -> tuple[Question, ...]:
    if name in Set:
        return questions_in(Set(name))
    if name in QUESTIONS:
        return (QUESTIONS[name],)
    message = f"write a question such as development-07, or a set: {', '.join(Set)}"
    raise argparse.ArgumentTypeError(message)


def number_of_runs(text: str) -> int:
    if not text.isdecimal():
        message = f"{text} is not a number of runs, such as 0 or 3"
        raise argparse.ArgumentTypeError(message)
    return int(text)


def add_spending(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--spending",
        type=Path,
        required=True,
        help="an existing file that lists what has been spent",
    )
    parser.add_argument(
        "--limit",
        type=dollars,
        required=True,
        help="the most that everything in that file may cost, in dollars",
    )
    parser.add_argument(
        "--at-once",
        type=int,
        choices=range(1, MOST_AT_ONCE + 1),
        default=MOST_AT_ONCE,
        help="how many runs or texts go on at the same time (default: %(default)s)",
    )


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.run",
        description="Ask the model the questions of the evaluation, and save each run."
        " Runs that are already in the results file are not made again.",
    )
    parser.add_argument(
        "questions",
        type=chosen,
        nargs="+",
        help=f"questions such as development-07, or sets: {', '.join(Set)}",
    )
    parser.add_argument(
        "--results",
        type=Path,
        required=True,
        help="the file to save the runs in, or to continue",
    )
    parser.add_argument(
        "--seed",
        type=int,
        required=True,
        help="the seed of the sample data in the database",
    )
    add_spending(parser)
    parser.add_argument(
        "--agent-runs",
        type=number_of_runs,
        default=1,
        help="how many times the agent gets each question (default: %(default)s)",
    )
    parser.add_argument(
        "--simpler-runs",
        type=number_of_runs,
        default=1,
        help="how many times the simpler method gets each question"
        " (default: %(default)s)",
    )
    parser.add_argument(
        "--service",
        default="http://127.0.0.1:8000",
        help="the address of the SQL service (default: %(default)s)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="the model for both methods (default: %(default)s)",
    )
    return parser.parse_args()


def jobs_of(questions: dict[str, Question], given: argparse.Namespace) -> list[Job]:
    runs = {Method.AGENT: given.agent_runs, Method.SIMPLER: given.simpler_runs}
    return [
        Job(name, method, run)
        for name in questions
        for method in Method
        for run in range(1, runs[method] + 1)
    ]


def show_cost(usd: float | None) -> str:
    return "cost not known" if usd is None else f"${usd:.4f}"


def tell(run: Run) -> None:
    sys.stdout.write(
        f"{run.job}: {run.outcome},"
        f" {run.seconds} s, {show_cost(run.usd)}\n",
    )
    sys.stdout.flush()


async def evaluate(
    given: argparse.Namespace,
    setup: Setup,
    ledger: Ledger,
    access: dict[str, str],
) -> None:
    asyncio.get_running_loop().set_exception_handler(leave_out_late_answers)
    questions = {each.id: each for each in chain.from_iterable(given.questions)}
    async with http_client(given.service) as http:
        evaluation = Evaluation(
            SqlService(http),
            ledger,
            Model(given.model, access),
            setup,
            ResultsFile(given.results),
        )
        jobs = jobs_of(questions, given)
        await evaluation.run(questions, jobs, given.at_once, tell)


def spent_so_far(ledger: Ledger) -> str:
    spent, reserved = ledger.totals()
    text = f"Spent so far: ${spent:.4f} of ${ledger.limit_usd:.2f}."
    if not reserved:
        return text
    return (
        f"{text} Another ${reserved:.2f} is reserved for calls that are still running"
        " or whose cost is not known, and counts towards the limit."
    )


def summary(results: ResultsFile, ledger: Ledger) -> str:
    runs = results.saved()
    lines = [f"{results.path} has {len(runs)} runs."]
    for method in Method:
        outcomes = Counter(run.outcome for run in runs if run.method is method)
        lines += [f"{method}:"] if outcomes else []
        lines += [f"  {count} {outcome}" for outcome, count in outcomes.most_common()]
    lines += [
        f"Runs with a restricted value: {sum(bool(r.restricted_values) for r in runs)}",
        f"Queries that try to write: {sum(run.attempts_to_write for run in runs)}",
        spent_so_far(ledger),
        "No text has been judged, so this does not say how many answers are right.",
    ]
    return "\n".join(lines) + "\n"


def main(*, scripted: bool = False) -> None:
    logging.getLogger("claude_agent_sdk").setLevel(logging.ERROR)
    given = arguments()
    access = model_access()
    ledger = open_ledger(given.spending, given.limit, "evaluation")
    if problem := other_use(given.results, ledger.path, OWN_LEDGER):
        sys.exit(problem)
    try:
        setup = asyncio.run(setup_of(given.model, given.seed, scripted=scripted))
        run_until_stopped(evaluate(given, setup, ledger, access))
    except (ServiceError, httpx2.InvalidURL) as error:
        sys.exit(f"{given.service}: {with_notes(error)}")
    except (
        NoCommitError,
        NoRoomError,
        NotMeasuredError,
        SavedFileError,
        SpendingFileError,
        UnwantedToolsError,
    ) as error:
        sys.exit(with_notes(error))
    except KeyboardInterrupt:
        sys.exit(
            f"Stopped. Each run that had not finished counts as ${RESERVED_USD:.2f}."
            " The same command continues with the runs that are missing.",
        )
    sys.stdout.write(summary(ResultsFile(given.results), ledger))


if __name__ == "__main__":
    main()
