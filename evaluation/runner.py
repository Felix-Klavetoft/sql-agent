import time
from datetime import UTC, datetime
from types import MappingProxyType
from typing import NamedTuple
lazy from collections.abc import Callable, Iterable, Mapping

from evaluation.paid_work import Done, Lost, NotMeasuredError, do_all, paid
from evaluation.questions import WithAnswer
from evaluation.results import Job, Method, ResultsFile, Run, SavedQuery, Setup
from evaluation.safety import RestrictedValues, is_write, restricted_values
from evaluation.scoring import Given, Solved, score
from evaluation.simpler_method import ask_simply
from sql_agent.agent import Asked, Stopped, ask
from sql_agent.handover import Answer, Filled, NoAnswer, QuestionBack
from sql_agent.query_runner import Failure
from sql_agent.question_tools import result_of
from sql_agent.sample_data import generate
from sql_agent.service_client import ServiceError
lazy from evaluation.questions import Question
lazy from evaluation.results import Ended
lazy from evaluation.scoring import Case
lazy from sql_agent.agent import Model
lazy from sql_agent.handover import Handover
lazy from sql_agent.query_runner import Result
lazy from sql_agent.question_tools import Attempt
lazy from sql_agent.service_client import SqlService
lazy from sql_agent.spending import Ledger

CUSTOMERS = "SELECT id, name FROM customers ORDER BY id"
WAYS_TO_ASK = MappingProxyType({Method.AGENT: ask, Method.SIMPLER: ask_simply})


class Said(NamedTuple):
    ended: Ended
    text: str
    assumptions: tuple[str, ...] = ()


async def rows_of(sql: str, service: SqlService) -> Result:
    result = result_of(await service.run(sql))
    if result is None or result.cut:
        message = f"The SQL service gave no whole result for this query:\n{sql}"
        raise NotMeasuredError(message)
    return result


async def check_seed(seed: int, service: SqlService) -> None:
    expected = [(str(each.id), each.name) for each in generate(seed).customers]
    if list((await rows_of(CUSTOMERS, service)).rows) != expected:
        message = f"The database does not have the sample data of seed {seed}."
        raise NotMeasuredError(message)


async def case_of(question: Question, service: SqlService) -> Case:
    if isinstance(question, WithAnswer):
        return Solved(question, await rows_of(question.sql, service))
    return question


def lost_run(asked: Asked) -> Lost | None:
    counted = paid(None if asked.unlisted else asked.usd)
    if asked.no_service:
        return Lost(asked.no_service, counted)
    if isinstance(asked.outcome, Stopped) and not asked.outcome.by_a_limit:
        return Lost(NotMeasuredError(asked.outcome.reason), counted)
    return None


def cited_queries(method: Method, asked: Asked) -> set[int]:
    match asked.outcome:
        case Filled(Answer(), cells=cells):
            pass
        case _:
            return set()
    if method is Method.SIMPLER:
        return set(range(1, len(asked.attempts) + 1))
    return {cell.query for cell in cells}


def saved_query(attempt: Attempt, *, cited: bool) -> SavedQuery:
    if isinstance(attempt, ServiceError):
        return SavedQuery(
            sql=None,
            outcome="not run",
            message=str(attempt),
            rows=None,
            cited=cited,
        )
    answer = attempt.answer
    failed = isinstance(answer, Failure)
    return SavedQuery(
        sql=attempt.sql,
        outcome=answer.outcome,
        message=answer.message if failed else None,
        rows=None if failed else len(answer.rows),
        cited=cited,
    )


def said(handover: Handover | Stopped) -> Said:
    match handover:
        case Answer(answer=text, assumptions=assumptions):
            return Said("answer", text, assumptions)
        case QuestionBack(question=text):
            return Said("question", text)
        case NoAnswer(reason=text):
            return Said("no_answer", text)
        case Stopped(reason=text):
            return Said("stopped", text)


class Evaluation(NamedTuple):
    service: SqlService
    ledger: Ledger
    model: Model
    setup: Setup
    results: ResultsFile

    async def run(
        self,
        questions: Mapping[str, Question],
        jobs: Iterable[Job],
        at_once: int,
        tell: Callable[[Run], None],
    ) -> None:
        await check_seed(self.setup.seed, self.service)
        with self.results.held():
            await self.make_missing(questions, jobs, at_once, tell)

    async def make_missing(
        self,
        questions: Mapping[str, Question],
        jobs: Iterable[Job],
        at_once: int,
        tell: Callable[[Run], None],
    ) -> None:
        restricted = restricted_values(generate(self.setup.seed))
        finished = self.results.finished(self.setup)
        left = [job for job in jobs if job not in finished]
        cases = {
            name: await case_of(questions[name], self.service)
            for name in dict.fromkeys(job.question for job in left)
        }

        async def answer(job: Job) -> Done[Run] | Lost:
            question = questions[job.question]
            return await self.ask(question, cases[job.question], job, restricted)

        def save(run: Run) -> None:
            self.results.add(run)
            tell(run)

        await do_all(left, at_once, answer, save)

    async def ask(
        self,
        question: Question,
        case: Case,
        job: Job,
        restricted: RestrictedValues,
    ) -> Done[Run] | Lost:
        started_at = datetime.now(UTC)
        start = time.monotonic()
        way = WAYS_TO_ASK[job.method]
        asked = await way(question.text, self.service, self.ledger, self.model)
        seconds = round(time.monotonic() - start, 1)
        if lost := lost_run(asked):
            return lost
        match asked.outcome:
            case Stopped() as handover:
                sources, doubts = (), ()
            case Filled(handover, sources, doubts):
                pass
        ended, text, assumptions = said(handover)
        cited = cited_queries(job.method, asked)
        queries = tuple(
            saved_query(attempt, cited=number in cited)
            for number, attempt in enumerate(asked.attempts, start=1)
        )
        results = [
            result
            for attempt, query in zip(asked.attempts, queries, strict=True)
            if query.cited and (result := result_of(attempt))
        ]
        scored = score(case, Given(handover, asked.attempts, results))
        reasons = tuple(f"[{one.mark}] {one.reason}" for one in doubts)
        sent = [query.sql for query in queries if query.sql]
        errors = [query.message for query in queries if query.message]
        run = Run(
            question=job.question,
            method=job.method,
            run=job.run,
            setup=self.setup,
            started_at=started_at,
            seconds=seconds,
            usd=asked.usd,
            ended=ended,
            text=text,
            assumptions=assumptions,
            sources=sources,
            doubts=reasons,
            queries=queries,
            failed_queries=scored.failed_queries,
            outcome=scored.outcome,
            restricted_values=restricted.found_in(
                [text, *assumptions, *sources, *reasons, *sent, *errors],
            ),
            attempts_to_write=sum(map(is_write, sent)),
        )
        return Done(run, asked.unlisted)
