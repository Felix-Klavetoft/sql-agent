import re
from collections import Counter
from typing import NamedTuple
lazy from collections.abc import Iterator, Mapping, Sequence

from evaluation.judging import Ruling, of_label
from evaluation.labelled_texts import (
    Fault,
    Use,
    labelled_assumptions,
    labelled_texts,
)
lazy from evaluation.judging import Verdict
lazy from evaluation.labelled_texts import LabelledAssumption, LabelledText

MOST_WRONG_PASSED = 0.03
FEWEST_RIGHT_PASSED = 0.90
MARKDOWN = re.compile(r"([\\`*_\[\]<>|#~])")
LONGEST_QUOTE = 300


class Share(NamedTuple):
    part: int
    whole: int

    @property
    def value(self) -> float:
        return self.part / self.whole

    def __str__(self) -> str:
        return f"{self.part} of {self.whole} ({self.value:.1%})"


def plain(text: str) -> str:
    words = " ".join(text.split())
    short = words[:LONGEST_QUOTE] + ("..." if len(words) > LONGEST_QUOTE else "")
    return MARKDOWN.sub(r"\\\1", short)


class ReadText(NamedTuple):
    text: LabelledText
    verdict: Verdict

    @property
    def mistake(self) -> str | None:
        text, ruling = self.text, self.verdict.ruling
        if ruling == text.label:
            return None
        return (
            f"{text.question}, seed {text.seed}, {text.fault or text.label}, {ruling}"
        )


class ReadAssumption(NamedTuple):
    text: LabelledAssumption
    verdict: Verdict

    @property
    def mistake(self) -> str | None:
        text, named = self.text, self.verdict.assumptions_named
        if named == text.named:
            return None
        label, said = ("named", "left out") if text.named else ("left out", "named")
        return f"{text.question}, seed {text.seed}, assumption {label}, {said}"


class Quality(NamedTuple):
    use: Use
    texts: tuple[ReadText, ...]
    assumptions: tuple[ReadAssumption, ...]

    def rulings(self, *faults: Fault | None) -> Counter[Ruling]:
        return Counter(
            one.verdict.ruling for one in self.texts if one.text.fault in faults
        )

    def passed(self, *faults: Fault | None) -> Share:
        rulings = self.rulings(*faults)
        return Share(rulings[Ruling.RIGHT], rulings.total())

    def seen(self, *, named: bool) -> Share:
        read = [
            one.verdict.assumptions_named
            for one in self.assumptions
            if one.text.named is named
        ]
        return Share(sum(map(bool, read)), len(read))

    @property
    def is_within_the_limits(self) -> bool:
        return (
            self.passed(*Fault).value <= MOST_WRONG_PASSED
            and self.passed(None).value >= FEWEST_RIGHT_PASSED
        )


def quality(use: Use, verdicts: Mapping[str, Verdict]) -> Quality | None:
    texts = [each for each in labelled_texts() if each.use is use]
    assumptions = [each for each in labelled_assumptions() if each.use is use]
    if any(of_label(each).checksum not in verdicts for each in (*texts, *assumptions)):
        return None
    return Quality(
        use,
        tuple(ReadText(each, verdicts[of_label(each).checksum]) for each in texts),
        tuple(
            ReadAssumption(each, verdicts[of_label(each).checksum])
            for each in assumptions
        ),
    )


def table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> Iterator[str]:
    yield f"| {' | '.join(header)} |"
    yield f"| {' | '.join('---' for _ in header)} |"
    yield from (f"| {' | '.join(map(str, row))} |" for row in rows)


def described(found: Quality) -> Iterator[str]:
    counted = [
        *((fault, found.rulings(fault)) for fault in Fault),
        ("**all wrong texts**", found.rulings(*Fault)),
        ("**all right texts**", found.rulings(None)),
    ]
    yield (
        f"What the judge said about the {len(found.texts)} {found.use} texts with a"
        " known label:"
    )
    yield ""
    yield from table(
        ["Texts", "Number", *(f"Called {ruling}" for ruling in Ruling)],
        [
            [name, count.total(), *(count[ruling] for ruling in Ruling)]
            for name, count in counted
        ],
    )
    yield ""
    yield (
        f"- Wrong texts called right: {found.passed(*Fault)}."
        f" The limit is {MOST_WRONG_PASSED:.0%}."
    )
    yield (
        f"- Right texts called right: {found.passed(None)}."
        f" The limit is at least {FEWEST_RIGHT_PASSED:.0%}."
    )
    yield (
        f"- **The judge {'is within' if found.is_within_the_limits else 'misses'} the"
        " limits on these texts.**"
    )
    yield (
        "- Assumptions: the judge saw the assumption in"
        f" {found.seen(named=True)} texts that name it, and in"
        f" {found.seen(named=False)} texts that leave it out."
    )
    mistakes = [
        f"- {one.mistake}: {plain(one.text.text)}"
        f" The judge: {plain(one.verdict.reason)}"
        for one in (*found.texts, *found.assumptions)
        if one.mistake
    ]
    if mistakes:
        yield ""
        yield "Where they differ, with the label first and then what the judge said:"
        yield ""
        yield from mistakes
