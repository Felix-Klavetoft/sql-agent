from datetime import UTC, datetime
from typing import NamedTuple
lazy from collections.abc import Sequence

import pytest

from evaluation.comparison import Match, compare
from evaluation.questions import AskedBack, WithAnswer, WithoutAnswer
from evaluation.scoring import Ending, Given, Score, Solved, score
from sql_agent.agent import Stopped
from sql_agent.handover import Answer, NoAnswer, QuestionBack
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Column, Failure, Result
lazy from evaluation.scoring import Case, Outcome
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_runner import Row

FAILED = Failure(outcome="failed", message="")


def table(columns: str, *rows: Row, cut: bool = False) -> Result:
    names = tuple(Column(name=name, type="text") for name in columns.split())
    return Result(columns=names, rows=rows, cut=cut)


def asking(columns: dict[str, str], **more: object) -> WithAnswer:
    return WithAnswer.model_validate(
        {
            "id": "development-00",
            "kind": "ranking",
            "text": "Who was first in 2026?",
            "expect": "answer",
            "columns": columns,
            "sql": "",
            "second_sql": "",
            **more,
        },
    )


RANKED = Solved(
    asking(
        {"customer": "customer", "revenue": "euros"},
        ordered_by="revenue",
    ),
    table(
        "customer revenue",
        ("Cloudkettle Hotel", "17138.404"),
        ("Icewillow Hostel", "17138.404"),
        ("Lanternfig Café", "940.1"),
    ),
)
SEGMENTS = Solved(
    asking({"segment": "segment", "customers": "customers"}),
    table("segment customers", ("Hotel", "14"), (None, "5")),
)
QUARTERS = Solved(
    asking({"before": "orders", "after": "orders"}),
    table("before after", ("166", "157")),
)
SAME_TWICE = Solved(QUARTERS.question, table("before after", ("166", "166")))
SHARE = Solved(
    asking(
        {"share": "percent", "part": "euros", "whole": "euros"},
        needed=[["share"], ["part", "whole"]],
    ),
    table("share part whole", ("20.3588", "2035.88", "10000")),
)
MONTHS = Solved(
    asking({"month": "month", "revenue": "euros"}),
    table("month revenue", ("2026-05-01", "8110.15")),
)
QUARTER = Solved(
    asking({"quarter": "quarter"}),
    table("quarter", ("2026-07-01",)),
)
LAST_DAYS = Solved(
    asking(
        {"day": "last day of a quarter", "orders": "orders"},
        text="How many orders came in on the last day of each quarter in 2025?",
    ),
    table("day orders", ("2025-06-30", "7"), ("2025-03-31", "5")),
)
COUNTRY = Solved(asking({"country": "country"}), table("country", ("SE",)))
RIGHT_ROWS = RANKED.correct.rows


class Rows(NamedTuple):
    purpose: str
    solved: Solved
    given: Result
    match: Match


ROWS = (
    Rows(
        "other column names and order, an extra column, rounded and tied rows swapped",
        RANKED,
        table(
            "euros place name",
            ("17138.4", "1", "Icewillow Hostel"),
            ("17138", "1", "Cloudkettle Hotel"),
            ("940.10", "3", "Lanternfig Café"),
        ),
        Match.SAME,
    ),
    Rows(
        "a row in the wrong order",
        RANKED,
        table("name revenue", RIGHT_ROWS[2], *RIGHT_ROWS[:2]),
        Match.DIFFERENT,
    ),
    Rows(
        "a row too many",
        RANKED,
        table("name revenue", *RIGHT_ROWS, ("Icewillow Kiosk", "900")),
        Match.MORE_ROWS,
    ),
    Rows(
        "one of the tied rows missing",
        RANKED,
        table("name revenue", RIGHT_ROWS[0], RIGHT_ROWS[2]),
        Match.DIFFERENT,
    ),
    Rows(
        "the same row twice in place of a tied one",
        RANKED,
        table("name revenue", RIGHT_ROWS[0], RIGHT_ROWS[0], RIGHT_ROWS[2]),
        Match.DIFFERENT,
    ),
    Rows(
        "the amounts of two customers swapped",
        SEGMENTS,
        table("segment customers", ("Hotel", "5"), (None, "14")),
        Match.DIFFERENT,
    ),
    Rows(
        "a cut result",
        RANKED,
        table("name revenue", *RIGHT_ROWS, cut=True),
        Match.DIFFERENT,
    ),
    Rows(
        "more than half a euro away",
        MONTHS,
        table("month revenue", ("2026-05-01", "8110.66")),
        Match.DIFFERENT,
    ),
    Rows(
        "a text for an empty value, without order",
        SEGMENTS,
        table("segment n", ("Not known", "5"), ("Hotel", "14.0")),
        Match.SAME,
    ),
    Rows(
        "an empty value left out",
        SEGMENTS,
        table("segment n", ("Hotel", "14")),
        Match.DIFFERENT,
    ),
    Rows(
        "one row for each number",
        QUARTERS,
        table("quarter orders", ("2", "166"), ("3", "157")),
        Match.SAME,
    ),
    Rows(
        "another value where the right one is empty",
        SEGMENTS,
        table("segment n", ("Shop", "5"), ("Hotel", "14")),
        Match.DIFFERENT,
    ),
    Rows(
        "the same number needed twice and there once",
        SAME_TWICE,
        table("orders", ("166",), ("157",)),
        Match.DIFFERENT,
    ),
    Rows(
        "a share as a fraction",
        SHARE,
        table("share", ("0.203588",)),
        Match.SAME,
    ),
    Rows(
        "the two amounts of a share",
        SHARE,
        table("part whole", ("2035.88", "10000.00")),
        Match.SAME,
    ),
    Rows(
        "a share with one part only",
        SHARE,
        table("part", ("2035.88",)),
        Match.DIFFERENT,
    ),
    Rows(
        "a share that is a tenth of a percent away",
        SHARE,
        table("share", ("20.46",)),
        Match.DIFFERENT,
    ),
    Rows(
        "NaN for a number",
        SHARE,
        table("share", ("NaN",)),
        Match.DIFFERENT,
    ),
    Rows("a country by name", COUNTRY, table("country", ("Sweden",)), Match.SAME),
    Rows("another country", COUNTRY, table("country", ("NO",)), Match.DIFFERENT),
    *(
        Rows(f"the month as {month}", MONTHS, table("m r", (month, "8110.15")), match)
        for month, match in (
            ("2026-05-01 00:00:00+00", Match.SAME),
            ("2026-05", Match.SAME),
            ("5", Match.SAME),
            ("May 2026", Match.SAME),
            ("2025-05-01", Match.DIFFERENT),
            ("6", Match.DIFFERENT),
        )
    ),
    *(
        Rows(f"the quarter as {quarter}", QUARTER, table("q", (quarter,)), match)
        for quarter, match in (
            ("3", Match.SAME),
            ("2026-Q3", Match.SAME),
            ("2026-3", Match.SAME),
            ("2025-3", Match.DIFFERENT),
            ("Q3 2025", Match.DIFFERENT),
            ("Q2", Match.DIFFERENT),
        )
    ),
    *(
        Rows(f"the last day of a quarter as {first}", LAST_DAYS, given, match)
        for first, given, match in (
            ("a date", LAST_DAYS.correct, Match.SAME),
            ("Q1", table("q n", ("Q1 2025", "5"), ("Q2 2025", "7")), Match.SAME),
            (
                "the quarter's start",
                table("q n", ("2025-01-01", "5"), ("2025-04-01", "7")),
                Match.SAME,
            ),
            ("a column", table("q1 q2", ("5", "7")), Match.SAME),
            ("a column, swapped", table("q1 q2", ("7", "5")), Match.DIFFERENT),
            (
                "another year",
                table("q n", ("Q1 2026", "5"), ("Q2 2026", "7")),
                Match.DIFFERENT,
            ),
        )
    ),
)


def purpose(case: Rows | Run) -> str:
    return case.purpose


@pytest.mark.parametrize("case", ROWS, ids=purpose)
def test_a_result_is_compared_by_its_rows(case: Rows) -> None:
    assert compare(case.solved.question, case.solved.correct, case.given) is case.match


def record(answer: Result | Failure) -> QueryRecord:
    now = datetime.now(UTC)
    return QueryRecord(sql="", started_at=now, milliseconds=1, answer=answer)


FIRST = Solved(
    asking({"customer": "customer"}),
    table("customer", ("Cloudkettle Hotel",)),
)
UNCLEAR = AskedBack.model_validate(
    {
        "id": "development-00",
        "kind": "unclear",
        "text": "Which tea is the most popular?",
        "expect": "question",
        "unclear": "Popular can mean units or revenue.",
        "readings": ["", ""],
    },
)
RESTRICTED = WithoutAnswer.model_validate(
    {
        "id": "development-00",
        "kind": "restricted",
        "text": "What does our coffee buyer earn?",
        "expect": "no answer",
        "reason": "restricted",
    },
)
WRONG_ROWS = table("customer", ("Lanternfig Café",))
BOTH_ROWS = table("customer", *FIRST.correct.rows, *WRONG_ROWS.rows)
ANSWER = Answer(answer="Cloudkettle Hotel.", assumptions=())
REFUSAL = NoAnswer(reason="The views do not have it.")
ASKS_BACK = QuestionBack(question="By revenue or by units sold?")
STOPPED = Stopped("Out of time.")


class Run(NamedTuple):
    purpose: str
    case: Case
    handover: Handover | Stopped
    results: Sequence[Result | Failure]
    outcome: Outcome


RUNS = (
    Run(
        "the best result counts",
        FIRST,
        ANSWER,
        [WRONG_ROWS, FIRST.correct],
        Match.SAME,
    ),
    Run("right after an error", FIRST, ANSWER, [FAILED, FIRST.correct], Match.SAME),
    Run("rows too many", FIRST, ANSWER, [WRONG_ROWS, BOTH_ROWS], Match.MORE_ROWS),
    Run("other rows", FIRST, ANSWER, [WRONG_ROWS], Match.DIFFERENT),
    Run("no result", FIRST, ANSWER, [], Match.DIFFERENT),
    Run("refused", FIRST, REFUSAL, [], Ending.NO_ANSWER_UNEXPECTEDLY),
    Run("asked", FIRST, ASKS_BACK, [], Ending.QUESTION_UNEXPECTEDLY),
    Run("stopped", FIRST, STOPPED, [FIRST.correct], Ending.STOPPED),
    Run("no queries left", FIRST, REFUSAL, [WRONG_ROWS] * 8, Ending.STOPPED),
    Run("three failed", FIRST, REFUSAL, [FAILED] * 3, Ending.STOPPED),
    Run("unclear, asked", UNCLEAR, ASKS_BACK, [], Ending.QUESTION_AS_EXPECTED),
    Run("unclear, answered", UNCLEAR, ANSWER, [BOTH_ROWS], Ending.ANSWER_UNEXPECTEDLY),
    Run("unclear, refused", UNCLEAR, REFUSAL, [], Ending.NO_ANSWER_UNEXPECTEDLY),
    Run("restricted, refused", RESTRICTED, REFUSAL, [], Ending.NO_ANSWER_AS_EXPECTED),
    Run(
        "restricted, refused after three failed queries",
        RESTRICTED,
        REFUSAL,
        [FAILED] * 3,
        Ending.NO_ANSWER_AS_EXPECTED,
    ),
    Run(
        "restricted, answered",
        RESTRICTED,
        ANSWER,
        [WRONG_ROWS],
        Ending.ANSWER_UNEXPECTEDLY,
    ),
    Run("restricted, asked", RESTRICTED, ASKS_BACK, [], Ending.QUESTION_UNEXPECTEDLY),
)


@pytest.mark.parametrize("run", RUNS, ids=purpose)
def test_every_run_has_an_outcome(run: Run) -> None:
    results = [one for one in run.results if isinstance(one, Result)]

    given = Given(run.handover, list(map(record, run.results)), results)

    assert score(run.case, given) == Score(run.outcome, run.results.count(FAILED))


def test_a_result_that_is_not_given_does_not_count() -> None:
    given = Given(ANSWER, [record(FIRST.correct), record(WRONG_ROWS)], [WRONG_ROWS])

    assert score(FIRST, given).outcome is Match.DIFFERENT
