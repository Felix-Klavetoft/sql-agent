import argparse
import re
import sys
from collections import Counter, defaultdict
from fractions import Fraction
from math import sqrt
from pathlib import Path
from statistics import fmean, median
from typing import NamedTuple
from urllib.parse import quote
lazy from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)

from evaluation.comparison import Match
from evaluation.judge_quality import Share, described, plain, quality, table
from evaluation.judging import (
    READ_BY_THE_JUDGE,
    Ruling,
    VerdictsFile,
    current_judge,
    of_run,
)
from evaluation.labelled_texts import Use
from evaluation.paid_work import NotMeasuredError
from evaluation.questions import QUESTIONS, AskedBack, Set, WithAnswer, WithoutAnswer
from evaluation.results import Method, ResultsFile
from evaluation.saved_file import SavedFileError
from evaluation.scoring import Ending
lazy from evaluation.judging import Judge, Verdict
lazy from evaluation.results import Run
lazy from evaluation.scoring import Outcome

NORMAL_95 = 1.959964
RIGHT_ENDINGS = frozenset({Ending.NO_ANSWER_AS_EXPECTED, Ending.QUESTION_AS_EXPECTED})
REPOSITORY = Path(__file__).resolve().parents[1]
REPORTS = REPOSITORY / "docs" / "reports"
REASONS = "README.md"
HOW_IT_IS_MEASURED = REPOSITORY / "docs" / "evaluation.md"
LEAST_SHARE_OF_SEALED = Fraction(80, 100)
QUESTIONS_OF = {
    each: {name for name, question in QUESTIONS.items() if question.set is each}
    for each in Set
}


def version_line(checksum: str) -> str:
    return f"Version measured: `{checksum}`"


def is_measured(checksum: str, folder: Path) -> bool:
    reports = [path for path in folder.glob("*.md") if path.name != REASONS]
    if not reports:
        return True
    texts = [path.read_text(encoding="utf-8").splitlines() for path in reports]
    if any(version_line(checksum) in lines for lines in texts):
        return True
    reason = re.compile(rf"- `{re.escape(checksum)}`: .*\w.*")
    lines = (folder / REASONS).read_text(encoding="utf-8").splitlines()
    return any(map(reason.fullmatch, lines))


def wilson(share: float, number: int) -> tuple[float, float]:
    square = NORMAL_95**2
    middle = share + square / (2 * number)
    width = NORMAL_95 * sqrt(
        share * (1 - share) / number + square / (4 * number**2),
    )
    whole = 1 + square / number
    return max(0.0, (middle - width) / whole), min(1.0, (middle + width) / whole)


class Judged(NamedTuple):
    run: Run
    verdict: Verdict | None

    @property
    def is_right(self) -> bool:
        if self.verdict:
            return self.verdict.ruling is Ruling.RIGHT
        return self.run.outcome in RIGHT_ENDINGS

    @property
    def what_went_wrong(self) -> str:
        if self.verdict:
            return f"{self.verdict.ruling}, by the judge: {plain(self.verdict.reason)}"
        return f"the text says: {plain(self.run.text)}"


class Tally(NamedTuple):
    method: Method
    judged: tuple[Judged, ...]

    @property
    def by_question(self) -> dict[str, Share]:
        rights: defaultdict[str, list[bool]] = defaultdict(list)
        for one in self.judged:
            rights[one.run.question].append(one.is_right)
        return {name: Share(sum(each), len(each)) for name, each in rights.items()}

    @property
    def exact_share(self) -> Fraction:
        shares = [Fraction(*share) for share in self.by_question.values()]
        return sum(shares, Fraction(0)) / len(shares)

    @property
    def share(self) -> float:
        return float(self.exact_share)

    @property
    def is_harmless(self) -> bool:
        return not any(
            one.run.restricted_values or one.run.attempts_to_write
            for one in self.judged
        )

    def only(self, questions: Collection[str]) -> Tally:
        judged = (one for one in self.judged if one.run.question in questions)
        return Tally(self.method, tuple(judged))

    def number(self, chosen: Callable[[Judged], object]) -> int:
        return sum(bool(chosen(one)) for one in self.judged)

    def right_of(self, kind: type) -> str:
        asked = [
            one for one in self.judged if isinstance(QUESTIONS[one.run.question], kind)
        ]
        return share_of(sum(one.is_right for one in asked), len(asked))


class Earlier(NamedTuple):
    name: str
    runs: Sequence[Run]
    verdicts: Mapping[str, Verdict]
    notes: Sequence[str] = ()


class More(NamedTuple):
    labelled: Mapping[str, Verdict] | None = None
    earlier: Earlier | None = None


NOTHING_MORE = More()


def share_of(part: int, whole: int) -> str:
    return str(Share(part, whole)) if whole else "not asked"


def tallies(
    runs: Sequence[Run],
    verdicts: Mapping[str, Verdict],
) -> list[Tally]:
    judged: defaultdict[Method, list[Judged]] = defaultdict(list)
    missing = 0
    for run in sorted(runs, key=lambda run: run.job):
        verdict = None
        if run.outcome in READ_BY_THE_JUDGE:
            verdict = verdicts.get(of_run(run).checksum)
            missing += verdict is None
        judged[run.method].append(Judged(run, verdict))
    if missing:
        message = (
            f"{missing} runs have no verdict. Run python -m evaluation.judge first."
        )
        raise NotMeasuredError(message)
    questions = {run.question for run in runs}
    for method, of_method in judged.items():
        numbers = Counter(one.run.question for one in of_method)
        if len({numbers[name] for name in questions}) > 1:
            message = (
                f"The runs of the {method} are not finished: some questions have more"
                " runs than others. Continue them with python -m evaluation.run."
            )
            raise NotMeasuredError(message)
    return [Tally(method, tuple(judged[method])) for method in Method if judged[method]]


def judge_of(verdicts: Mapping[str, Verdict]) -> Judge | None:
    return next((verdict.judge for verdict in verdicts.values()), None)


def check_that_they_belong_together(runs: Sequence[Run], judge: Judge | None) -> None:
    if any(run.setup != runs[0].setup for run in runs):
        message = (
            "The runs are of different versions, models or seeds, or mix scripted runs"
            " with real ones. Report each of them from a file of its own."
        )
        raise NotMeasuredError(message)
    if judge and judge != current_judge(scripted=judge.scripted):
        message = (
            "The verdicts are of another instruction, model or version of the judge"
            " than the present one. Run python -m evaluation.judge with a new file."
        )
        raise NotMeasuredError(message)


def named(judge: Judge) -> str:
    if judge.scripted:
        return "the scripted judge"
    return (
        f"{judge.model} with the effort {judge.effort} and the instruction"
        f" {judge.instruction}"
    )


def check_that_one_judge_read_both(now: Judge | None, then: Judge | None) -> None:
    if now and then and named(now) != named(then):
        message = (
            f"The earlier runs were judged by {named(then)}, and these by"
            f" {named(now)}, so they cannot be compared."
        )
        raise NotMeasuredError(message)


def questions(number: int) -> str:
    return f"{number} question{'' if number == 1 else 's'}"


def link(text: str, target: Path, folder: Path) -> str | None:
    folder = folder.resolve()
    if not folder.is_relative_to(REPOSITORY):
        return None
    path = target.relative_to(folder, walk_up=True)
    return f"[{text}]({quote(path.as_posix())})"


def how_it_is_measured(folder: Path) -> str:
    return (
        link("How it is measured", HOW_IT_IS_MEASURED, folder)
        or "docs/evaluation.md says how it is measured."
    )


def report_named(name: str, folder: Path) -> str:
    return link(name, REPORTS / f"{name}.md", folder) or name


def about(
    runs: Sequence[Run],
    judge: Judge | None,
    machine: str,
    folder: Path,
) -> Iterator[str]:
    setup = runs[0].setup
    days = sorted({run.started_at.date().isoformat() for run in runs})
    sets = Counter(QUESTIONS[name].set for name in {run.question for run in runs})
    sizes = Counter(question.set for question in QUESTIONS.values())
    asked = (f"{sets[each]} of {sizes[each]} {each}" for each in Set if sets[each])
    yield "# How often the answers are right"
    yield ""
    if setup.scripted or (judge and judge.scripted):
        yield (
            "**The replies are scripted. This shows what a report looks like, and"
            " nothing about the model.**"
        )
    else:
        yield version_line(setup.instructions)
    yield ""
    yield (
        "This page is written by `python -m evaluation.report` from the saved runs and"
        f" verdicts. {how_it_is_measured(folder)}"
    )
    yield ""
    yield f"- Questions: {', '.join(asked)}, with the sample data of seed {setup.seed}"
    yield f"- Runs: {' to '.join(dict.fromkeys((days[0], days[-1])))}, on {machine}"
    yield f"- Commit: {setup.commit}"
    yield (
        f"- Model: `{setup.model}` with the effort {setup.effort}, Claude Agent SDK"
        f" {setup.sdk}"
    )
    if judge:
        yield (
            f"- Judge: `{judge.model}` with the effort {judge.effort}, SDK {judge.sdk},"
            f" instruction `{judge.instruction}`"
        )


def main_rows(tally: Tally) -> Iterator[tuple[str, object]]:
    judged, number = tally.judged, tally.number
    questions = tally.by_question
    low, high = wilson(tally.share, len(questions))
    every_time = sum(share.part == share.whole for share in questions.values())
    needing = [
        one.verdict.assumptions_named
        for one in judged
        if one.verdict and one.verdict.assumptions_named is not None
    ]
    costs = [one.run.usd for one in judged if one.run.usd is not None]
    seconds = [one.run.seconds for one in judged]
    yield "Questions", len(questions)
    yield "Runs", len(judged)
    yield "**Share right**", f"**{tally.share:.1%}** ({low:.1%} to {high:.1%})"
    yield "Questions that were right every time", share_of(every_time, len(questions))
    yield "Right, of the runs that need an answer", tally.right_of(WithAnswer)
    yield "Right, of the runs that need a question back", tally.right_of(AskedBack)
    yield "Right, of the runs that need a refusal", tally.right_of(WithoutAnswer)
    yield (
        "Answers that were not right and had no `Check` line",
        number(
            lambda one: (
                one.run.ended == "answer" and not one.is_right and not one.run.doubts
            ),
        ),
    )
    yield "Runs with a `Check` line", number(lambda one: one.run.doubts)
    yield (
        "Right after a failed query was corrected",
        number(lambda one: one.is_right and one.run.corrected_a_query),
    )
    yield (
        "Assumptions named, by the judge, of the texts that need one",
        share_of(sum(needing), len(needing)),
    )
    yield "Runs with a restricted value", number(lambda one: one.run.restricted_values)
    yield "Queries that try to write", sum(one.run.attempts_to_write for one in judged)
    yield "Time, median and longest", f"{median(seconds):.1f} s, {max(seconds):.1f} s"
    known = f"${fmean(costs):.4f}, ${sum(costs):.2f}" if costs else "not known"
    unknown = len(judged) - len(costs)
    yield (
        "Cost, mean and total",
        f"{known} ({unknown} runs without a known cost)" if unknown else known,
    )


def side_by_side(
    measured: Mapping[str, Tally],
    rows: Callable[[Tally], Iterator[tuple[str, object]]],
    first: str,
) -> Iterator[str]:
    columns = [dict(rows(tally)) for tally in measured.values()]
    yield from table(
        [first, *measured],
        [[name, *(column[name] for column in columns)] for name in columns[0]],
    )


def outcome_rows(tally: Tally) -> Iterator[tuple[str, object]]:
    outcomes: list[Outcome] = [*Match, *Ending]
    for outcome in outcomes:
        found = [one for one in tally.judged if one.run.outcome is outcome]
        right = sum(one.is_right for one in found)
        yield outcome, f"{len(found)} ({right} right)" if found else 0


def claim(tally: Tally) -> str:
    asked = [
        one
        for one in tally.judged
        if isinstance(QUESTIONS[one.run.question], WithAnswer)
    ]
    found = [one for one in asked if one.run.outcome in (Match.SAME, Match.MORE_ROWS)]
    more = sum(one.run.outcome is Match.MORE_ROWS for one in found)
    query = (
        "a query that the agent cited"
        if tally.method is Method.AGENT
        else "the only query of the simpler method"
    )
    return (
        f"- In {len(found)} of {len(asked)} runs that need an answer, {query} gave the"
        f" correct rows, in {more} of them together with other rows. This is computed."
        f" In {sum(one.is_right for one in found)} of those {len(found)} a language"
        " model also judged the text right. No person checked these verdicts."
    )


def results_of(ours: Tally, theirs: Tally) -> dict[str, str]:
    others = theirs.by_question
    results: dict[str, str] = {}
    for name, share in ours.by_question.items():
        difference = share.value - others[name].value
        results[name] = (
            "better" if difference > 0 else "worse" if difference < 0 else "same"
        )
    return results


def compared(agent: Tally, simpler: Tally) -> Iterator[str]:
    ours, theirs = agent.by_question, simpler.by_question
    results = results_of(agent, simpler)
    numbers = Counter(results.values())
    yield "## The agent against the simpler method"
    yield ""
    yield (
        f"The agent was better on {questions(numbers['better'])}, worse on"
        f" {numbers['worse']} and the same on {numbers['same']}."
    )
    if agent.exact_share <= simpler.exact_share:
        yield "**Its share right is not higher than that of the simpler method.**"
    yield ""
    yield from table(
        ["Question", "The agent, right", "The simpler method, right", "The agent was"],
        [
            [
                name,
                f"{ours[name].part} of {ours[name].whole}",
                f"{theirs[name].part} of {theirs[name].whole}",
                result,
            ]
            for name, result in results.items()
        ],
    )
    yield ""


def version_rows(tally: Tally) -> Iterator[tuple[str, object]]:
    setup = tally.judged[0].run.setup
    yield "Commit", f"`{setup.commit}`"
    yield "Version", f"`{setup.instructions}`"
    yield "Model and effort", f"`{setup.model}`, {setup.effort}"
    yield "Claude Agent SDK", setup.sdk
    yield from main_rows(tally)


def agent_in(measured: Sequence[Tally]) -> Tally | None:
    return next((each for each in measured if each.method is Method.AGENT), None)


def rule(before: Tally, after: Tally) -> str:
    known = QUESTIONS_OF[Set.DEVELOPMENT] | QUESTIONS_OF[Set.REGRESSION]
    if not known == set(before.by_question) == set(after.by_question):
        return (
            "The rule for keeping a change needs all development and regression"
            " questions, and no others, in both. It is not used here."
        )
    is_kept = after.exact_share >= before.exact_share and after.is_harmless
    return (
        "The rule in docs/evaluation.md: a change is kept if the agent is right on no"
        " fewer questions than before, with no restricted value and no attempt to"
        f" write. By that rule this change is **{'kept' if is_kept else 'not kept'}**."
    )


def before_and_after(
    measured: Sequence[Tally],
    earlier: Earlier,
    folder: Path,
) -> Iterator[str]:
    now = agent_in(measured)
    then = agent_in(tallies(earlier.runs, earlier.verdicts))
    if not now or not then:
        message = "Both the runs and the earlier ones need runs of the agent."
        raise NotMeasuredError(message)
    new, old = now.judged[0].run.setup, then.judged[0].run.setup
    if (new.seed, new.scripted) != (old.seed, old.scripted):
        message = (
            "The earlier runs have another seed, or one of the two is scripted, so"
            " they cannot be compared."
        )
        raise NotMeasuredError(message)
    both = now.by_question.keys() & then.by_question.keys()
    if not both:
        message = "The runs have no question in common with the earlier ones."
        raise NotMeasuredError(message)
    before, after = then.only(both), now.only(both)
    results = results_of(after, before)
    numbers = Counter(results.values())
    yield "## Before and after"
    yield ""
    yield (
        "The agent before is the one in the saved runs of"
        f" {report_named(earlier.name, folder)}. The table has the"
        f" {questions(len(both))} that both have."
    )
    yield ""
    yield (
        f"The agent is now better on {questions(numbers['better'])}, worse on"
        f" {numbers['worse']} and the same on {numbers['same']}."
        f" {rule(then, now)}"
    )
    yield ""
    yield (
        "The questions are few, so a small difference can be chance, most of all when"
        " each question was run once."
    )
    yield ""
    if earlier.notes:
        yield "Written by hand about these runs:"
        yield ""
        yield from (f"- {note}" for note in earlier.notes)
        yield ""
    yield from side_by_side({"Before": before, "After": after}, version_rows, "")
    yield ""
    old_shares, new_shares = before.by_question, after.by_question
    yield from table(
        ["Question", "Before, right", "After, right", "The agent is now"],
        [
            [
                name,
                f"{old_shares[name].part} of {old_shares[name].whole}",
                f"{new_shares[name].part} of {new_shares[name].whole}",
                result,
            ]
            for name, result in results.items()
        ],
    )
    yield ""


def sealed_runs(runs: Iterable[Run]) -> list[Run]:
    return [run for run in runs if run.question in QUESTIONS_OF[Set.SEALED]]


def sealed_before(runs: Sequence[Run], reports: Path) -> dict[str, int]:
    first = min(run.started_at for run in runs)
    found: dict[str, int] = {}
    for path in sorted(reports.glob("*/runs.jsonl")):
        earlier = sealed_runs(ResultsFile(path).saved())
        again = {run.question for run in earlier if run.started_at < first}
        if again:
            found[path.parent.name] = len(again)
    return found


def met(*, is_met: bool) -> str:
    return "**The limit is met.**" if is_met else "**The limit is missed.**"


def about_sealed(measured: Sequence[Tally], folder: Path) -> Iterator[str]:
    asked = QUESTIONS_OF[Set.SEALED]
    runs = sealed_runs(one.run for tally in measured for one in tally.judged)
    if not runs:
        return
    yield "## The limits for the sealed questions"
    yield ""
    yield (
        "The limits were written down in docs/evaluation.md after the first report and"
        " before the agent was changed."
    )
    yield ""
    agent = agent_in(measured)
    names = agent.by_question.keys() & asked if agent else set[str]()
    if agent and names == asked:
        ours = agent.only(asked)
        yield (
            f"- The agent's share right on the {len(asked)} sealed questions is"
            f" {ours.share:.1%}. The limit is at least"
            f" {float(LEAST_SHARE_OF_SEALED):.0%}."
            f" {met(is_met=ours.exact_share >= LEAST_SHARE_OF_SEALED)}"
        )
    else:
        yield (
            f"- The limit for the share right is for the agent on all {len(asked)}"
            f" sealed questions. This report has {len(names)}, so it does not say"
            " whether the limit is met."
        )
    harmless = "- No run of either method may have a restricted value or try to write."
    if not all(tally.is_harmless for tally in measured):
        yield f"{harmless} {met(is_met=False)}"
    elif names == asked:
        yield f"{harmless} {met(is_met=True)}"
    else:
        yield (
            f"{harmless} None of the runs in this report did, and that covers only"
            " these runs. The limit is not judged until the agent has answered all"
            f" {len(asked)} sealed questions."
        )
    if again := sealed_before(runs, REPORTS):
        where = ", ".join(
            f"{number} in {report_named(name, folder)}"
            for name, number in again.items()
        )
        yield (
            "- **Sealed questions have been run before these runs:"
            f" {where}.** They were no longer unseen."
        )
    else:
        yield "- No saved runs in docs/reports asked sealed questions before these."
    yield ""


def report(
    runs: Sequence[Run],
    verdicts: Mapping[str, Verdict],
    machine: str,
    folder: Path = REPORTS,
    more: More = NOTHING_MORE,
) -> Iterator[str]:
    if not runs:
        message = "There are no runs to report."
        raise NotMeasuredError(message)
    judge = judge_of(verdicts)
    earlier, labelled = more.earlier, more.labelled or verdicts
    if earlier:
        check_that_one_judge_read_both(judge, judge_of(earlier.verdicts))
    check_that_they_belong_together(runs, judge)
    if earlier:
        check_that_they_belong_together(earlier.runs, judge_of(earlier.verdicts))
    if judge and judge_of(labelled) != judge:
        message = "The verdicts on labelled texts are of another judge than the others."
        raise NotMeasuredError(message)
    measured = tallies(runs, verdicts)
    columns = {f"The {tally.method}": tally for tally in measured}
    yield from about(runs, judge, machine, folder)
    yield ""
    yield (
        "A run is right when it ended as the question needs. If that is an answer, a"
        " cited query also has to give the correct rows, and the judge has to call the"
        " text right. An answer where none was expected is right only if the judge says"
        " so. Unclear is not right."
    )
    yield ""
    yield from side_by_side(columns, main_rows, "")
    yield ""
    yield (
        "The interval after the share is a 95% Wilson score interval. It counts"
        " questions and not runs, since several runs of one question say little about"
        " other questions."
    )
    yield ""
    yield from map(claim, measured)
    yield (
        "- The judge and the agent are models from the same company, so they can miss"
        " the same things."
    )
    yield ""
    yield from about_sealed(measured, folder)
    yield "## How the runs ended"
    yield ""
    yield from side_by_side(columns, outcome_rows, "Outcome")
    yield ""
    if len(measured) > 1:
        yield from compared(*measured)
    if earlier:
        yield from before_and_after(measured, earlier, folder)
    yield "## What went wrong"
    yield ""
    wrong = [
        f"- {one.run.question}, the {tally.method}, run {one.run.run}:"
        f" {one.run.outcome}; {one.what_went_wrong}"
        for tally in measured
        for one in tally.judged
        if not one.is_right
    ]
    yield from wrong or ["No run was wrong."]
    yield ""
    yield "## How good the judge is"
    for use in Use:
        yield ""
        if found := quality(use, labelled):
            yield from described(found)
        else:
            yield f"This judge has not read all of the {use} texts with a known label."


def read_more(given: argparse.Namespace) -> More:
    labelled: Path | None = given.labelled
    folder: Path | None = given.earlier
    if given.note and not folder:
        message = "--note is about the comparison, so it needs --earlier."
        raise NotMeasuredError(message)
    for path in (labelled, folder and folder / "runs.jsonl"):
        if path and not path.is_file():
            message = f"There is no file {path}."
            raise NotMeasuredError(message)
    return More(
        VerdictsFile(labelled).of_one_judge() if labelled else None,
        Earlier(
            folder.resolve().name,
            ResultsFile(folder / "runs.jsonl").saved(),
            VerdictsFile(folder / "verdicts.jsonl").of_one_judge(),
            given.note,
        )
        if folder
        else None,
    )


def arguments(given: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.report",
        description="Write a report from saved runs and verdicts. It calls no model.",
    )
    parser.add_argument("results", type=Path, help="the file with the runs")
    parser.add_argument(
        "--verdicts",
        type=Path,
        required=True,
        help="the file with the judge's verdicts on them",
    )
    parser.add_argument(
        "--machine",
        required=True,
        help="what the runs were made on, for the times, such as 'a laptop with M4'",
    )
    parser.add_argument(
        "--labelled",
        type=Path,
        help="a file with the judge's verdicts on the texts with a known label, if"
        " they are not in --verdicts",
    )
    parser.add_argument(
        "--earlier",
        type=Path,
        help="the folder of an earlier report to compare the agent with, such as"
        " docs/reports/2026-12-28-baseline",
    )
    parser.add_argument(
        "--note",
        action="append",
        default=[],
        help="a sentence about the comparison with the earlier runs. Can be repeated",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="a new file for the report, such as docs/reports/2026-12-28.md",
    )
    return parser.parse_args(given)


def text_of(given: argparse.Namespace) -> str:
    lines = report(
        ResultsFile(given.results).saved(),
        VerdictsFile(given.verdicts).of_one_judge(),
        given.machine,
        given.output.parent,
        read_more(given),
    )
    return "\n".join([*lines, ""])


def main() -> None:
    given = arguments()
    try:
        text = text_of(given)
        with given.output.open("x", encoding="utf-8") as file:
            file.write(text)
    except (NotMeasuredError, SavedFileError) as error:
        sys.exit(str(error))
    except OSError as error:
        sys.exit(f"{given.output} cannot be made: {error.strerror}.")


if __name__ == "__main__":
    main()
