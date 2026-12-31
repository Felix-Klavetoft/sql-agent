from dataclasses import dataclass
from typing import Annotated, Literal, NamedTuple
lazy from collections.abc import Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)
lazy from claude_agent_sdk import HookContext, HookInput, HookJSONOutput

from sql_agent.loose_numbers import known_numbers
from sql_agent.markup import with_round_brackets
from sql_agent.places import Cell, Doubt, Filling
from sql_agent.query_record import QueryRecord
from sql_agent.question_tools import WORD_LIST, QuestionTools, result_of

MAX_CORRECTIONS = 2
NO_RESULT = (
    "An answer needs a query that gave a result, and there is none."
    " Run a query, ask one question back, or hand over no_answer."
)
PAST_THE_LIMIT = (
    "You asked for more queries than you have, so only no_answer can be handed over."
)
CORRECT_THEM = "Point each number and name to its row, or leave it out."
MAY_BE_WRONG = (
    "The app compared the text with the rows, and these may be wrong. The app can be"
    " wrong too, so correct them, or leave them as they are if they are right:"
)
NOTHING_LEFT = "A text has nothing in it when its places are filled in."
WHOLE_MESSAGE = "Hand over the whole message again."

type Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Answer(Message):
    outcome: Literal["answer"] = "answer"
    answer: Text
    assumptions: tuple[Text, ...]


class QuestionBack(Message):
    outcome: Literal["question"] = "question"
    question: Text


class NoAnswer(Message):
    outcome: Literal["no_answer"] = "no_answer"
    reason: Text


type Handover = Answer | QuestionBack | NoAnswer

HANDOVER: TypeAdapter[Handover] = TypeAdapter(
    Annotated[Handover, Field(discriminator="outcome")],
)
FORMS = "\n".join(
    form.model_dump_json()
    for form in (
        Answer(
            answer="{1.1.name} is first with {1.1.revenue euros}, or"
            " {share 1.1.revenue 1.total} of all revenue.",
            assumptions=("...",),
        ),
        QuestionBack(question="..."),
        NoAnswer(reason="..."),
    )
)


class HandoverError(Exception):
    def __init__(self, reason: str, doubts: Sequence[Doubt] = ()) -> None:
        super().__init__(reason)
        self.doubts = doubts


class Filled(NamedTuple):
    message: Handover
    sources: tuple[str, ...] = ()
    doubts: tuple[Doubt, ...] = ()
    cells: tuple[Cell, ...] = ()
    marked: tuple[tuple[Cell, ...], ...] = ()


def sent_back(problems: Sequence[str], doubts: Sequence[Doubt]) -> str:
    lines: list[str] = []
    if problems:
        lines += ["These numbers and names cannot be shown:"]
        lines += [f"- {problem}" for problem in problems]
        lines += [CORRECT_THEM]
    if doubts:
        lines += [MAY_BE_WRONG]
        lines += [f"- {{{doubt.place}}}: {doubt.reason}." for doubt in doubts]
    return "\n".join([*lines, WHOLE_MESSAGE])


def fill(handover: Handover, question: str, tools: QuestionTools) -> Filled:
    records = [one for one in tools.attempts if isinstance(one, QueryRecord)]
    queries = [record.sql for record in records if result_of(record)]
    known = known_numbers(question, WORD_LIST, queries)
    filling = Filling(tools.attempts, known)
    cells: tuple[Cell, ...] = ()

    def filled(template: str) -> str:
        text = filling.text(template)
        if not text.strip() and not filling.problems:
            filling.problems.append(NOTHING_LEFT)
        return template if filling.problems else text

    match handover:
        case Answer():
            answer = filled(handover.answer)
            cells = tuple(filling.cells)
            message = Answer(
                answer=answer,
                assumptions=tuple(map(filled, handover.assumptions)),
            )
        case QuestionBack():
            message = QuestionBack(question=filled(handover.question))
        case NoAnswer():
            message = NoAnswer(reason=filled(handover.reason))
    if filling.problems:
        reason = sent_back(filling.problems, filling.doubts)
        raise HandoverError(reason, filling.doubts)
    return Filled(
        message,
        tuple(map(with_round_brackets, filling.sources)),
        tuple(
            doubt._replace(reason=with_round_brackets(doubt.reason))
            for doubt in filling.doubts
        ),
        cells,
        tuple(filling.marked),
    )


def read_handover(text: str, question: str, tools: QuestionTools) -> Filled:
    try:
        handover = HANDOVER.validate_json(text[text.find("{") : text.rfind("}") + 1])
    except ValidationError:
        message = f"The last message has to be one of these JSON objects:\n{FORMS}"
        raise HandoverError(message) from None
    if tools.went_past_the_limit and not isinstance(handover, NoAnswer):
        raise HandoverError(PAST_THE_LIMIT)
    if isinstance(handover, Answer) and not any(map(result_of, tools.attempts)):
        raise HandoverError(NO_RESULT)
    return fill(handover, question, tools)


@dataclass
class HandoverCheck:
    question: str
    tools: QuestionTools
    accepted: Filled | None = None
    corrections: int = 0
    doubts_were_sent: bool = False

    async def on_stop(
        self,
        event: HookInput,
        _tool_use_id: str | None,
        _context: HookContext,
    ) -> HookJSONOutput:
        if event["hook_event_name"] != "Stop":
            return {}
        text = event.get("last_assistant_message", "")
        try:
            filled = read_handover(text, self.question, self.tools)
        except HandoverError as error:
            if self.corrections == MAX_CORRECTIONS:
                return {}
            self.corrections += 1
            reason, doubts = str(error), error.doubts
        else:
            self.accepted = filled
            if not filled.doubts or self.doubts_were_sent:
                return {}
            reason, doubts = sent_back((), filled.doubts), filled.doubts
        self.doubts_were_sent |= bool(doubts)
        return {"decision": "block", "reason": reason}
