import argparse
import asyncio
import logging
import sys
from collections import Counter
from pathlib import Path

from evaluation.judge_quality import described, quality
from evaluation.judging import (
    READ_BY_THE_JUDGE,
    Judging,
    VerdictsFile,
    current_judge,
    of_label,
    of_run,
)
from evaluation.labelled_texts import Use, labelled_assumptions, labelled_texts
from evaluation.paid_work import NotMeasuredError, with_notes
from evaluation.results import ResultsFile
from evaluation.run import add_spending, show_cost, spent_so_far
from evaluation.saved_file import SavedFileError
from sql_agent.agent import RESERVED_USD
from sql_agent.agent_program import UnwantedToolsError, leave_out_late_answers
from sql_agent.command import OWN_LEDGER, model_access, open_ledger, other_use
from sql_agent.spending import NoRoomError, SpendingFileError
from sql_agent.stopping import run_until_stopped
from sql_agent.whole_lines import is_same_file
lazy from evaluation.judging import ToJudge, Verdict

USES = {use.replace(" ", "-"): use for use in Use}


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.judge",
        description="Let a language model read texts and say whether they are right."
        " Texts that already have a verdict in the file are not read again.",
    )
    parser.add_argument(
        "texts",
        help=f"{' or '.join(USES)} for the texts with a known label, or the results"
        " file of the runs to judge",
    )
    parser.add_argument(
        "--verdicts",
        type=Path,
        required=True,
        help="the file to save the verdicts in, or to continue",
    )
    add_spending(parser)
    return parser.parse_args()


def chosen(texts: str) -> list[ToJudge]:
    if texts in USES:
        labelled = (*labelled_texts(), *labelled_assumptions())
        return [of_label(each) for each in labelled if each.use is USES[texts]]
    path = Path(texts)
    if not path.is_file():
        sys.exit(f"There is no file {path}. Write {', '.join(USES)} or a results file.")
    runs = ResultsFile(path).saved()
    return [of_run(run) for run in runs if run.outcome in READ_BY_THE_JUDGE]


def tell(verdict: Verdict) -> None:
    sys.stdout.write(
        f"{verdict.question}: {verdict.ruling}, {verdict.seconds} s,"
        f" {show_cost(verdict.usd)}\n",
    )
    sys.stdout.flush()


async def judge_all(judging: Judging, texts: list[ToJudge], at_once: int) -> None:
    asyncio.get_running_loop().set_exception_handler(leave_out_late_answers)
    await judging.run(texts, at_once, tell)


def summary(texts: str, judged: list[ToJudge], judging: Judging) -> str:
    verdicts = judging.verdicts.of_one_judge()
    lines: list[str] = []
    if texts in USES and (found := quality(USES[texts], verdicts)):
        lines += [*described(found), ""]
    else:
        rulings = Counter(verdicts[one.checksum].ruling for one in judged)
        lines += [f"{len(judged)} texts were read. No person checked the verdicts."]
        lines += [f"  {count} {ruling}" for ruling, count in rulings.most_common()]
    lines += [spent_so_far(judging.ledger)]
    return "\n".join(lines) + "\n"


def main(*, scripted: bool = False) -> None:
    logging.getLogger("claude_agent_sdk").setLevel(logging.ERROR)
    given = arguments()
    access = model_access()
    ledger = open_ledger(given.spending, given.limit, "evaluation")
    verdicts: Path = given.verdicts
    if problem := other_use(verdicts, ledger.path, OWN_LEDGER):
        sys.exit(problem)
    if given.texts not in USES and is_same_file(verdicts, Path(given.texts)):
        sys.exit(f"{verdicts} has the runs in it. Name another file.")
    judge = current_judge(scripted=scripted)
    judging = Judging(judge, access, ledger, VerdictsFile(verdicts))
    try:
        texts = chosen(given.texts)
        run_until_stopped(judge_all(judging, texts, given.at_once))
    except (
        NoRoomError,
        NotMeasuredError,
        SavedFileError,
        SpendingFileError,
        UnwantedToolsError,
    ) as error:
        sys.exit(with_notes(error))
    except KeyboardInterrupt:
        sys.exit(
            f"Stopped. Each text that was being read counts as ${RESERVED_USD:.2f}."
            " The same command continues with the texts that are missing.",
        )
    sys.stdout.write(summary(given.texts, texts, judging))


if __name__ == "__main__":
    main()
