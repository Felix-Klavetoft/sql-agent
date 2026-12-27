lazy from collections.abc import Iterator, Sequence

from sql_agent.agent import Stopped
from sql_agent.handover import Answer, Filled, NoAnswer, QuestionBack
from sql_agent.markup import visible
from sql_agent.query_runner import Result
from sql_agent.service_client import ServiceError
lazy from sql_agent.agent import Asked
lazy from sql_agent.query_record import QueryRecord
lazy from sql_agent.question_tools import Attempt

SCREEN_ROWS = 50
CELL_CHARACTERS = 60
NO_ASSUMPTIONS = "The agent named none."
ASK_AGAIN = "Ask again, with the answer to this in your question."


def indented(text: str) -> Iterator[str]:
    for line in visible(text, "\n").split("\n"):
        yield f"  {line}".rstrip()


def counted(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def query_text(record: QueryRecord, address: str) -> Iterator[str]:
    shown = visible(record.sql, "\n\t")
    lines = counted(shown.count("\n") + 1, "line")
    if shown == record.sql:
        yield f"  The query, {lines}:"
    else:
        yield f"  The query, {lines}, with characters that do not print written out."
        yield f"  For an hour at most, the exact query is at {address}"
    yield shown


def cell(value: str | None) -> str:
    text = "NULL" if value is None else visible(value)
    if len(text) <= CELL_CHARACTERS:
        return text
    return text[: CELL_CHARACTERS - 1] + "…"


def table(result: Result) -> Iterator[str]:
    header = ["row", *(cell(column.name) for column in result.columns)]
    rows = [
        [str(number), *map(cell, row)]
        for number, row in enumerate(result.rows[:SCREEN_ROWS], start=1)
    ]
    widths = [max(map(len, column)) for column in zip(header, *rows, strict=True)]
    to_the_right = [True, *(column.is_number for column in result.columns)]

    def line(cells: Sequence[str]) -> str:
        placed = zip(cells, widths, to_the_right, strict=True)
        texts = [c.rjust(w) if right else c.ljust(w) for c, w, right in placed]
        return f"  {' | '.join(texts)}".rstrip()

    yield line(header)
    yield f"  {'-+-'.join('-' * width for width in widths)}"
    yield from map(line, rows)


def attempt_title(number: int, attempt: Attempt) -> str:
    if isinstance(attempt, ServiceError):
        return f"Query {number}: did not run"
    answer = attempt.answer
    if not isinstance(answer, Result):
        return f"Query {number}: {answer.outcome.replace('_', ' ')}"
    cut = ", cut" if answer.cut else ""
    return f"Query {number}: {counted(len(answer.rows), 'row')}{cut}"


def cut_note(result: Result) -> str:
    rows = counted(len(result.rows), "row")
    return f"CUT: the SQL service stopped after {rows}. There are more."


def query_section(record: QueryRecord, service_url: str) -> Iterator[str]:
    answer = record.answer
    address = f"{service_url.rstrip('/')}/queries/{record.id}"
    if not isinstance(answer, Result):
        yield from query_text(record, address)
        yield ""
        yield from indented(answer.message)
        return
    yield from query_text(record, address)
    yield ""
    yield from table(answer)
    if answer.cut:
        yield f"  {cut_note(answer)}"
    if len(answer.rows) > SCREEN_ROWS:
        yield f"  The first {SCREEN_ROWS} are shown here. For an hour at most, the"
        yield f"  others are at {address}"


def attempt_section(number: int, attempt: Attempt, service_url: str) -> Iterator[str]:
    yield attempt_title(number, attempt)
    if isinstance(attempt, ServiceError):
        yield from indented(str(attempt))
    else:
        yield from query_section(attempt, service_url)


def outcome_section(asked: Asked) -> Iterator[str]:
    outcome = asked.outcome
    match outcome if isinstance(outcome, Stopped) else outcome.message:
        case Answer(answer=text, assumptions=assumptions):
            yield "Answer"
            yield from indented(text)
            yield ""
            yield "Assumptions"
            for assumption in assumptions or (NO_ASSUMPTIONS,):
                yield from indented(assumption)
        case QuestionBack(question=text):
            yield "The agent asks"
            yield from indented(text)
            yield ""
            yield ASK_AGAIN
        case NoAnswer(reason=text) | Stopped(reason=text):
            yield "No answer"
            yield from indented(text)
    if isinstance(outcome, Filled) and outcome.sources:
        yield ""
        yield "Where the numbers come from"
        for number, source in enumerate(outcome.sources, start=1):
            yield from indented(f"[{number}] {source}")
        for doubt in outcome.doubts:
            yield from indented(f"Check [{doubt.mark}]: {doubt.reason}.")


def screen(asked: Asked, service_url: str) -> str:
    sections = [
        outcome_section(asked),
        *(
            attempt_section(number, attempt, service_url)
            for number, attempt in enumerate(asked.attempts, start=1)
        ),
    ]
    return "\n\n".join("\n".join(section) for section in sections) + "\n"
