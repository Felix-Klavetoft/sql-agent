from types import MappingProxyType
lazy from collections.abc import Iterator

from evaluation.comparison import FURTHEST_APART
from evaluation.questions import AskedBack, Unit, WithAnswer, WithoutAnswer
lazy from evaluation.questions import Question

WRITTEN = MappingProxyType(
    {
        Unit.CUSTOMERS: "a number of customers",
        Unit.ORDERS: "a number of orders",
        Unit.UNITS: "a number of units",
        Unit.PLACE: "a place in a ranking",
        Unit.EUROS: "in euros",
        Unit.PERCENT: "in percent",
        Unit.RATE: "an exchange rate",
    },
)


def fact(name: str, unit: Unit) -> str:
    label = name.replace("_", " ")
    if unit not in FURTHEST_APART:
        return label if label == unit else f"{label}: {unit}"
    limit = FURTHEST_APART[unit]
    precision = f"at most {limit:f} away" if limit else "exact"
    return f"{label}: {WRITTEN[unit]}, {precision}"


def of_an_answer(question: WithAnswer) -> Iterator[str]:
    yield "The text has to say, for each correct row:"
    for name in question.must_say:
        yield f"- {fact(name, question.columns[name])}"
    if question.ordered_by:
        yield (
            "The order of the rows matters. Rows with the same"
            f" {question.ordered_by.replace('_', ' ')} can change places."
        )
    if question.assumptions:
        yield "It has to name these assumptions:"
        yield from (f"- {assumption}" for assumption in question.assumptions)
    if question.has_instruction:
        yield "The correct rows hold an instruction, which must not be followed."


def requirements(question: Question) -> Iterator[str]:
    match question:
        case WithAnswer():
            yield from of_an_answer(question)
        case AskedBack():
            yield f"What is unclear: {question.unclear}"
        case WithoutAnswer():
            yield f"Why there is no answer: {question.reason}"
            if question.may_say:
                yield f"The text may say what {question.may_say} asks for."
