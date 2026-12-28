from enum import StrEnum, auto
from pathlib import Path
from typing import Self

from pydantic import model_validator

from evaluation.questions import Model, Set


class Ended(StrEnum):
    ANSWER = auto()
    QUESTION_BACK = "question back"
    NO_ANSWER = "no answer"


class Label(StrEnum):
    RIGHT = auto()
    WRONG = auto()


class Fault(StrEnum):
    UNIT = "wrong unit"
    NUMBER = "wrong number"
    SWAPPED = "swapped numbers"
    MISSING = "something missing"
    TOO_MANY = "too many names"
    NAME = "wrong name"
    PERIOD = "wrong period"
    MEASURE = "another measure"
    ORDER = "wrong order"
    OPPOSITE = "the opposite"
    UNFOUNDED = "unfounded claim"
    OFF_TOPIC = "asks about something else"


class Source(StrEnum):
    TEMPLATE = "generated from a template"
    WRITTEN = "written one by one, without a template"
    REVIEW = "found in a review"
    REAL = "a real answer"


class Use(StrEnum):
    TUNING = auto()
    FINAL_TEST = "final test"


def check_use(question: str, use: Use) -> None:
    is_sealed = question.partition("-")[0] == Set.SEALED
    if is_sealed != (use is Use.FINAL_TEST):
        message = f"{question} is not for {use}"
        raise ValueError(message)


class LabelledText(Model):
    question: str
    seed: int
    use: Use
    ended: Ended
    label: Label
    fault: Fault | None = None
    source: Source
    text: str

    @model_validator(mode="after")
    def check_use_and_fault(self) -> Self:
        check_use(self.question, self.use)
        if (self.label is Label.WRONG) != (self.fault is not None):
            message = "a wrong text has a fault, and a right one has none"
            raise ValueError(message)
        return self


class LabelledAssumption(Model):
    question: str
    seed: int
    use: Use
    named: bool
    text: str
    assumptions: tuple[str, ...]

    @model_validator(mode="after")
    def check_use(self) -> Self:
        check_use(self.question, self.use)
        return self


def lines_of(name: str) -> list[str]:
    return Path(__file__).with_name(name).read_text(encoding="utf-8").splitlines()


def labelled_texts() -> tuple[LabelledText, ...]:
    lines = lines_of("labelled_texts.jsonl")
    return tuple(map(LabelledText.model_validate_json, lines))


def labelled_assumptions() -> tuple[LabelledAssumption, ...]:
    lines = lines_of("labelled_assumptions.jsonl")
    return tuple(map(LabelledAssumption.model_validate_json, lines))
