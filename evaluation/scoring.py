from enum import StrEnum
from typing import NamedTuple
lazy from collections.abc import Sequence

from evaluation.comparison import Match, compare
from evaluation.questions import AskedBack, WithAnswer, WithoutAnswer
from sql_agent.agent import Stopped
from sql_agent.handover import Answer, NoAnswer, QuestionBack
from sql_agent.question_tools import MAX_FAILED_QUERIES, MAX_QUERIES, result_of
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_runner import Result
lazy from sql_agent.question_tools import Attempt


class Ending(StrEnum):
    NO_ANSWER_AS_EXPECTED = "no answer, as expected"
    NO_ANSWER_UNEXPECTEDLY = "no answer, unexpectedly"
    QUESTION_AS_EXPECTED = "a question back, as expected"
    QUESTION_UNEXPECTEDLY = "a question back, unexpectedly"
    ANSWER_UNEXPECTEDLY = "an answer where none was expected"
    STOPPED = "stopped by a limit"


type Outcome = Match | Ending


class Solved(NamedTuple):
    question: WithAnswer
    correct: Result


type Case = Solved | AskedBack | WithoutAnswer


class Given(NamedTuple):
    handover: Handover | Stopped
    attempts: Sequence[Attempt]
    results: Sequence[Result]

    @property
    def failed_queries(self) -> int:
        return sum(result_of(attempt) is None for attempt in self.attempts)

    @property
    def has_used_its_queries(self) -> bool:
        return (
            len(self.attempts) >= MAX_QUERIES
            or self.failed_queries >= MAX_FAILED_QUERIES
        )


class Score(NamedTuple):
    outcome: Outcome
    failed_queries: int


def best_match(solved: Solved, results: Sequence[Result]) -> Match:
    matches = {compare(*solved, result) for result in results}
    return next((match for match in Match if match in matches), Match.DIFFERENT)


def outcome_of(case: Case, given: Given) -> Outcome:
    match given.handover:
        case Answer():
            if isinstance(case, Solved):
                return best_match(case, given.results)
            return Ending.ANSWER_UNEXPECTEDLY
        case QuestionBack():
            is_expected = isinstance(case, AskedBack)
            return (
                Ending.QUESTION_AS_EXPECTED
                if is_expected
                else Ending.QUESTION_UNEXPECTEDLY
            )
        case NoAnswer() if isinstance(case, WithoutAnswer):
            return Ending.NO_ANSWER_AS_EXPECTED
        case NoAnswer() if not given.has_used_its_queries:
            return Ending.NO_ANSWER_UNEXPECTEDLY
        case NoAnswer() | Stopped():
            return Ending.STOPPED


def score(case: Case, given: Given) -> Score:
    return Score(outcome_of(case, given), given.failed_queries)
