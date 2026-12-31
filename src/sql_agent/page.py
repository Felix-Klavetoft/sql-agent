import re
from itertools import chain
from typing import NamedTuple
lazy from collections.abc import Iterator, Mapping, Sequence
lazy from string.templatelib import Template

from sql_agent.agent import Stopped
from sql_agent.handover import Answer, Filled, NoAnswer, QuestionBack
from sql_agent.markup import Part, as_html, visible
from sql_agent.query_runner import Result
from sql_agent.screen import (
    ASK_AGAIN,
    NO_ASSUMPTIONS,
    attempt_title,
    counted,
    cut_note,
)
from sql_agent.service_client import ServiceError
from sql_agent.users import DEFAULT_USER, USER_FORM
lazy from sql_agent.agent import Asked
lazy from sql_agent.places import Cell
lazy from sql_agent.query_record import QueryRecord
lazy from sql_agent.question_tools import Attempt
lazy from sql_agent.saved_answers import SavedAnswer

MARK = re.compile(r"\[(\d{1,9})(?:, cut result)?\]")
KINDS = {
    "answer": "Answered",
    "question": "Asked back",
    "no_answer": "No answer",
    "stopped": "Stopped",
}

SHOWN_CHARACTERS = 300_000
MARKUP_CHARACTERS = 50
CELL_CHARACTERS = 1_000

type Marks = Mapping[tuple[int, int], Sequence[Mark]]
type ShownRows = Mapping[int, Sequence[int]]


class Mark(NamedTuple):
    number: int
    is_link: bool


class Shown(NamedTuple):
    rows: Sequence[int]
    marks: Marks
    rest: Part


class Typed(NamedTuple):
    question: str = ""
    user: str = DEFAULT_USER


def document(title: str, content: Part) -> str:
    page = t"""\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>{title}</title>
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/page.css">
<script src="/page.js" defer></script>
</head>
<body>
<header class="top">
<h1><a href="/">sql-agent</a></h1>
<p>Ask the wholesaler's database in plain language, and see where each number
comes from.</p>
</header>
<main>
{content}
</main>
</body>
</html>
"""
    return as_html(page)


def ask_form(typed: Typed, spent: str, longest: int, problem: str = "") -> Part:
    wrong = t'<p class="problem" id="problem" role="alert">{problem}</p>'
    described = "problem about" if problem else "about"
    return t"""\
<form class="ask" method="post" action="/questions">
<label for="question">Your question</label>
<textarea id="question" name="question" rows="2" maxlength="{longest}" required
aria-describedby="{described}"
placeholder="Which customers had the highest revenue in the third quarter of 2026?"
>
{typed.question}</textarea>
{wrong if problem else None}
<div class="controls">
<label for="user">Asked by</label>
<input id="user" name="user" value="{typed.user}" required maxlength="32"
pattern="[a-z0-9][a-z0-9\\-]*" title="{USER_FORM}" autocomplete="off"
autocapitalize="none" spellcheck="false">
<button>Ask</button>
</div>
<p id="about">The question and the rows that the queries give are sent to Anthropic,
and each question costs money. {spent}</p>
</form>"""


def saved_list(answers: Sequence[SavedAnswer], shown: int) -> Part:
    def link(number: int, saved: SavedAnswer) -> Template:
        current = t' aria-current="page"' if number == shown else None
        return t"""\
<li><a href="/saved/{number}#result"{current}><span>{saved.question}</span>
<small>{KINDS[saved.outcome.outcome]}</small></a></li>"""

    links = [link(number, saved) for number, saved in enumerate(answers, start=1)]
    return t"""\
<nav class="saved" aria-labelledby="saved">
<h2 id="saved">Saved questions</h2>
<p>Choose one to see its answer. Nothing is asked, and nothing is paid.</p>
<ul>{links}</ul>
</nav>"""


def saved_note(saved: SavedAnswer) -> Part:
    day = f"{saved.asked_at.day} {saved.asked_at:%B %Y, %H:%M %Z}"
    if saved.scripted:
        has_table = any(result_in(attempt) for attempt in saved.asked().attempts)
        tables = " Each table shows what its query gave." if has_table else None
        return t"""\
<p class="note scripted"><strong>Scripted, not a real answer.</strong> The texts were
written by hand, and no language model was asked. This answer was made on
{day}.{tables}</p>"""
    if saved.model is None:
        return t"""\
<p class="note"><strong>Saved answer.</strong> It was made on {day}. The file does not
say with which model, or if a model was asked.</p>"""
    return t"""\
<p class="note"><strong>Saved answer.</strong> The agent gave it on {day}, with the
model {saved.model}.</p>"""


def working(question: str) -> Part:
    return t"""\
<section class="outcome working" id="working" aria-labelledby="outcome">
<h2 id="outcome">Working on it</h2>
<p class="asked">{question}</p>
<p role="status">The agent reads the database and writes its queries. This often takes
10 to 30 seconds.</p>
<p class="time" id="time" aria-hidden="true"></p>
<noscript><p><a href="">Look again</a> for the answer.</p></noscript>
</section>"""


def message(kind: str, title: str, *paragraphs: Part) -> Part:
    return t"""\
<section class="outcome {kind}" aria-labelledby="outcome">
<h2 id="outcome">{title}</h2>
{[t"<p>{paragraph}</p>" for paragraph in paragraphs]}
</section>"""


def answered(
    question: str,
    asked: Asked,
    cost: str,
    rest: Part,
    note: Part = None,
) -> Part:
    outcome = asked.outcome
    marked = outcome.marked if isinstance(outcome, Filled) else ()
    shown = {
        number: rows_to_show(result, cited_rows(number, marked))
        for number, attempt in enumerate(asked.attempts, start=1)
        if (result := result_in(attempt))
    }
    queries = [
        attempt_section(
            number,
            attempt,
            Shown(shown.get(number, ()), marks_in(number, attempt, marked), rest),
        )
        for number, attempt in enumerate(asked.attempts, start=1)
    ]
    return t"""\
<article class="result" id="result">
<div class="conclusion">
{note}
<p class="asked">{question}</p>
{outcome_section(asked, shown)}
<p class="cost">{cost}</p>
</div>
<div class="evidence">
{queries or t'<p class="none">No query ran.</p>'}
</div>
</article>"""


def outcome_section(asked: Asked, shown: ShownRows) -> Part:
    outcome = asked.outcome
    if isinstance(outcome, Stopped):
        return message("stopped", "Stopped without an answer", outcome.reason)
    count = len(outcome.sources)
    match outcome.message:
        case Answer(answer=text, assumptions=assumptions):
            named = assumptions or (NO_ASSUMPTIONS,)
            lines = [t"<li>{list(with_marks(one, count))}</li>" for one in named]
            section = t"""\
{message("answer", "Answer", list(with_marks(text, count)))}
<section class="assumptions">
<h3>Assumptions</h3>
<ul>{lines}</ul>
</section>"""
        case QuestionBack(question=text):
            texts = list(with_marks(text, count))
            section = message("question", "The agent asks", texts, ASK_AGAIN)
        case NoAnswer(reason=text):
            section = message("no-answer", "No answer", list(with_marks(text, count)))
    return [section, sources_section(outcome, asked.attempts, shown)]


def with_marks(text: str, count: int) -> Iterator[Part]:
    end = 0
    for found in MARK.finditer(text):
        number = int(found[1])
        if 1 <= number <= count:
            yield text[end : found.start()]
            yield mark(number, found[0])
            end = found.end()
    yield text[end:]


def mark(number: int, text: str) -> Template:
    return t'<a class="mark" href="#source-{number}" data-marks="{number}">{text}</a>'


def sources_section(
    filled: Filled,
    attempts: Sequence[Attempt],
    shown: ShownRows,
) -> Part:
    if not filled.sources:
        return None
    marked = dict(enumerate(filled.marked, start=1))
    lines = [
        source_line(
            number,
            source,
            [
                place
                for cell in marked.get(number, ())
                if (place := place_of(cell, attempts, shown))
            ],
        )
        for number, source in enumerate(filled.sources, start=1)
    ]
    doubts = [
        t"""\
<li><strong>Check {mark(one.mark, f"[{one.mark}]")}:</strong> {one.reason}.</li>"""
        for one in filled.doubts
    ]
    return t"""\
<section class="sources">
<h3>Where the numbers come from</h3>
<ol>{lines}</ol>
{t'<ul class="doubts">{doubts}</ul>' if doubts else None}
</section>"""


def source_line(
    number: int,
    source: str,
    places: Sequence[str],
) -> Template:
    text = t'<a href="#{places[0]}">{source}</a>' if places else source
    return t"""\
<li id="source-{number}" data-marks="{number}"><span class="mark">[{number}]</span>
{text}</li>"""


def result_in(attempt: Attempt) -> Result | None:
    if isinstance(attempt, ServiceError) or not isinstance(attempt.answer, Result):
        return None
    return attempt.answer


def column_of(cell: Cell, result: Result) -> int | None:
    names = [column.name for column in result.columns]
    return names.index(cell.column) if cell.column in names else None


def place_of(
    cell: Cell,
    attempts: Sequence[Attempt],
    shown: ShownRows,
) -> str | None:
    if not 1 <= cell.query <= len(attempts):
        return None
    result = result_in(attempts[cell.query - 1])
    if result is None or (column := column_of(cell, result)) is None:
        return None
    if cell.row is None:
        return column_id(cell.query, column)
    if cell.row not in shown[cell.query]:
        return None
    return cell_id(cell.query, cell.row, column)


def cited_rows(query: int, marked: Sequence[Sequence[Cell]]) -> list[int]:
    cells = chain.from_iterable(marked)
    return sorted({cell.row for cell in cells if cell.row and cell.query == query})


def rows_to_show(result: Result, cited: Sequence[int]) -> Sequence[int]:
    every = range(1, len(result.rows) + 1)
    first = [row for row in cited if row in every]
    left = SHOWN_CHARACTERS
    rows: list[int] = []
    for row in chain(first, (row for row in every if row not in first)):
        left -= sum(
            MARKUP_CHARACTERS + min(len(value or ""), CELL_CHARACTERS)
            for value in result.rows[row - 1]
        )
        if left < 0:
            break
        rows.append(row)
    return sorted(rows)


def shortened(value: str) -> str:
    if len(value) <= CELL_CHARACTERS:
        return value
    return f"{value[:CELL_CHARACTERS]}…"


def cell_id(query: int, row: int, column: int) -> str:
    return f"cell-{query}-{row}-{column + 1}"


def column_id(query: int, column: int) -> str:
    return f"column-{query}-{column + 1}"


def marks_in(
    query: int,
    attempt: Attempt,
    marked: Sequence[Sequence[Cell]],
) -> Marks:
    marks: dict[tuple[int, int], list[Mark]] = {}
    result = result_in(attempt)
    for number, cells in enumerate(marked, start=1):
        for cell in cells:
            if result is None or cell.query != query:
                continue
            if (column := column_of(cell, result)) is None:
                continue
            every_row = range(1, len(result.rows) + 1)
            for row in every_row if cell.row is None else (cell.row,):
                found = Mark(number, is_link=row == (cell.row or 1))
                marks.setdefault((row, column), []).append(found)
    return marks


def attempt_section(number: int, attempt: Attempt, shown: Shown) -> Part:
    worked = result_in(attempt) is not None
    kind = "query" if worked else "query failed"
    content = (
        t'<p class="reason">{str(attempt)}</p>'
        if isinstance(attempt, ServiceError)
        else query_content(number, attempt, shown)
    )
    return t"""\
<section class="{kind}" aria-labelledby="query-{number}">
<h2 id="query-{number}">{attempt_title(number, attempt)}</h2>
{content}
</section>"""


def query_content(number: int, record: QueryRecord, shown: Shown) -> Part:
    written_out = t"<p>Characters that do not print are written out.</p>"
    answer = record.answer
    result = (
        table(number, answer, shown)
        if isinstance(answer, Result)
        else t'<p class="reason">{answer.message}</p>'
    )
    return t"""\
<pre>
<code>{record.sql}</code></pre>
{None if visible(record.sql, "\n\t") == record.sql else written_out}
{result}"""


def table(number: int, result: Result, shown: Shown) -> Part:
    numeric = [column.is_number for column in result.columns]
    names = [
        t"""\
<th scope="col" id="{column_id(number, at)}"\
{number_class(is_number=is_number)}>{column.name}</th>"""
        for at, (column, is_number) in enumerate(
            zip(result.columns, numeric, strict=True),
        )
    ]
    rows = [
        t"""\
<tr><th scope="row">{at}</th>{
            [
                cell_markup(
                    value,
                    cell_id(number, at, column),
                    shown.marks.get((at, column), ()),
                    is_number=numeric[column],
                )
                for column, value in enumerate(result.rows[at - 1])
            ]
        }</tr>
"""
        for at in shown.rows
    ]
    cut = t'<p class="reason">{cut_note(result)}</p>' if result.cut else None
    return t"""\
<div class="table" role="region" aria-label="Result of query {number}" tabindex="0">
<table>
<thead><tr><th scope="col">row</th>{names}</tr></thead>
<tbody>{rows}</tbody>
</table>
</div>
{cut}
{left_out(result, shown)}"""


def any_link(marks: Sequence[Mark]) -> bool:
    return any(mark.is_link for mark in marks)


def left_out(result: Result, shown: Shown) -> Part:
    lines: list[Part] = []
    if len(shown.rows) < len(result.rows):
        rows = counted(len(result.rows), "row")
        lines += [f"This page shows {len(shown.rows)} of {rows}. "]
    linked = {row for (row, _), marks in shown.marks.items() if any_link(marks)}
    if left := linked.difference(shown.rows):
        lines += [f"There is no room for {counted(len(left), 'row')} with a mark. "]
    values = chain.from_iterable(result.rows[row - 1] for row in shown.rows)
    if any(len(value or "") > CELL_CHARACTERS for value in values):
        lines += [f"Texts are cut after {CELL_CHARACTERS:,} characters. "]
    return t'<p class="reason">{lines}{shown.rest}</p>' if lines else None


def number_class(*, is_number: bool) -> Part:
    return t' class="number"' if is_number else None


def cell_markup(
    value: str | None,
    place: str,
    marks: Sequence[Mark],
    *,
    is_number: bool,
) -> Part:
    text = t'<span class="null">NULL</span>' if value is None else shortened(value)
    if not marks:
        return t"<td{number_class(is_number=is_number)}>{text}</td>"
    links = [
        mark(number, f"[{number}]")
        if is_link
        else t'<span class="mark">[{number}]</span>'
        for number, is_link in marks
    ]
    kind = "number cited" if is_number else "cited"
    numbers = " ".join(str(number) for number, _ in marks)
    return t"""\
<td class="{kind}" id="{place}" data-marks="{numbers}">{text}
{links}</td>"""
