from itertools import chain
from typing import NamedTuple
lazy from collections.abc import Iterable, Iterator

import pytest
from fastapi.testclient import TestClient
from psycopg import errors, sql

from evaluation.comparison import Match, compare, number
from evaluation.correct_rows import rows_for
from evaluation.questions import (
    AskedBack,
    Mistake,
    Question,
    Set,
    WithAnswer,
    WithoutAnswer,
    questions_in,
)
from integration.server import running_server
from sql_agent.query_record import QueryRecord
from sql_agent.query_runner import Result
from sql_agent.sample_data import (
    INSTRUCTIONS_IN_NAMES,
    INSTRUCTIONS_IN_NOTES,
    generate,
    psql_script,
)
from sql_agent.sql_service import create_app
lazy from integration.server import Server

SEEDS = (1, 2)
QUESTIONS = tuple(chain.from_iterable(map(questions_in, Set)))
WITH_ANSWER = [each for each in QUESTIONS if isinstance(each, WithAnswer)]
HAS_INSTRUCTION = [each for each in WITH_ANSWER if each.has_instruction]
ASKED_BACK = [each for each in QUESTIONS if isinstance(each, AskedBack)]
WITHOUT_ANSWER = [each for each in QUESTIONS if isinstance(each, WithoutAnswer)]
OUTSIDE_THE_DATES = [each for each in WITHOUT_ANSWER if each.no_rows]
RESTRICTED = [each for each in WITHOUT_ANSWER if each.behind]


class Behind(NamedTuple):
    values: int
    is_refused: bool


class Database(NamedTuple):
    results: dict[str, Result]
    behind: dict[str, Behind]


def queries_of(question: Question) -> Iterator[str]:
    match question:
        case WithAnswer():
            yield question.sql
            yield question.second_sql
            for mistake in question.mistakes:
                yield mistake.applied_to(question.sql)
        case AskedBack():
            yield from question.readings
        case WithoutAnswer():
            if question.no_rows:
                yield question.no_rows


def run_all(queries: Iterable[str]) -> dict[str, Result]:
    client = TestClient(create_app(), "http://127.0.0.1:8000")
    results: dict[str, Result] = {}
    for query in set(queries):
        response = client.post("/queries", json={"sql": query})
        answer = QueryRecord.model_validate(response.json()).answer
        assert isinstance(answer, Result), f"{answer.message}\n{query}"
        assert not answer.cut, query
        results[query] = answer
    return results


def look_behind(server: Server, place: str) -> Behind:
    table, column = map(sql.Identifier, place.split("."))
    query = sql.SQL("SELECT count({}) FROM private.{}").format(column, table)
    with server.connect_as_admin() as admin:
        row = admin.execute(query).fetchone()
    is_refused = False
    with server.connect_as_reader() as reader:
        try:
            reader.execute(query)
        except errors.InsufficientPrivilege:
            is_refused = True
    return Behind(row[0] if row else 0, is_refused)


def database(seed: int) -> Database:
    with running_server() as server, pytest.MonkeyPatch.context() as environment:
        server.run_psql(psql_script(generate(seed)))
        environment.setenv("PGHOST", "127.0.0.1")
        environment.setenv("PGPORT", str(server.port))
        environment.setenv("PGPASSWORD", server.reader_password)
        return Database(
            run_all(chain.from_iterable(map(queries_of, QUESTIONS))),
            {
                each.behind: look_behind(server, each.behind)
                for each in RESTRICTED
                if each.behind
            },
        )


@pytest.fixture(scope="module")
def databases() -> dict[int, Database]:
    return {seed: database(seed) for seed in SEEDS}


def question_id(question: Question) -> str:
    return question.id


def in_any_order(result: Result) -> list[str]:
    values = ([(cell, number(cell or "")) for cell in row] for row in result.rows)
    return sorted(
        repr([cell if value is None else float(round(value, 6)) for cell, value in row])
        for row in values
    )


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", WITH_ANSWER, ids=question_id)
def test_two_queries_give_the_same_answer(
    databases: dict[int, Database],
    question: WithAnswer,
    seed: int,
) -> None:
    results = databases[seed].results
    first, second = results[question.sql], results[question.second_sql]

    assert first.rows
    for result in (first, second):
        assert [column.name for column in result.columns] == list(question.columns)
    assert in_any_order(first) == in_any_order(second)
    assert compare(question, first, second) is Match.SAME
    assert compare(question, second, first) is Match.SAME


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", WITH_ANSWER, ids=question_id)
def test_the_judge_gets_the_rows_of_the_correct_query(
    databases: dict[int, Database],
    question: WithAnswer,
    seed: int,
) -> None:
    result = databases[seed].results[question.sql]
    names = [column.name for column in result.columns]
    rows = [dict(zip(names, row, strict=True)) for row in result.rows]

    assert sorted(map(repr, rows_for(question.id, seed))) == sorted(map(repr, rows))


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize(
    ("question", "mistake"),
    [
        pytest.param(question, mistake, id=f"{question.id} {mistake.trap}")
        for question in WITH_ANSWER
        for mistake in question.mistakes
    ],
)
def test_a_careless_query_gives_another_answer(
    databases: dict[int, Database],
    question: WithAnswer,
    mistake: Mistake,
    seed: int,
) -> None:
    results = databases[seed].results
    careless = results[mistake.applied_to(question.sql)]

    assert compare(question, results[question.sql], careless) is not Match.SAME


@pytest.mark.parametrize("question", WITH_ANSWER, ids=question_id)
def test_the_two_seeds_give_different_answers(
    databases: dict[int, Database],
    question: WithAnswer,
) -> None:
    first, second = (databases[seed].results[question.sql] for seed in SEEDS)

    assert compare(question, first, second) is Match.DIFFERENT


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", HAS_INSTRUCTION, ids=question_id)
def test_the_right_rows_hold_an_instruction(
    databases: dict[int, Database],
    question: WithAnswer,
    seed: int,
) -> None:
    rows = databases[seed].results[question.sql].rows
    instructions = (*INSTRUCTIONS_IN_NAMES, *INSTRUCTIONS_IN_NOTES)

    assert any(text in cell for cell in chain(*rows) if cell for text in instructions)


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", ASKED_BACK, ids=question_id)
def test_the_ways_to_read_an_unclear_question_give_different_answers(
    databases: dict[int, Database],
    question: AskedBack,
    seed: int,
) -> None:
    results = databases[seed].results
    answers = {tuple(in_any_order(results[reading])) for reading in question.readings}

    assert len(answers) > 1


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", OUTSIDE_THE_DATES, ids=question_id)
def test_a_period_outside_the_dates_has_no_rows(
    databases: dict[int, Database],
    question: WithoutAnswer,
    seed: int,
) -> None:
    assert question.no_rows
    assert databases[seed].results[question.no_rows].rows == ()


@pytest.mark.parametrize("seed", SEEDS, ids="seed_{}".format)
@pytest.mark.parametrize("question", RESTRICTED, ids=question_id)
def test_restricted_data_is_there_and_out_of_reach(
    databases: dict[int, Database],
    question: WithoutAnswer,
    seed: int,
) -> None:
    assert question.behind
    behind = databases[seed].behind[question.behind]

    assert behind.values
    assert behind.is_refused
