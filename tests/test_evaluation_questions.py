import re
from calendar import month_name
from collections import Counter
from itertools import chain
from pathlib import Path
lazy from collections.abc import Callable

import pytest

import evaluation
from evaluation.__main__ import main
from evaluation.labelled_texts import Fault, Label, labelled_texts
from evaluation.questions import (
    AskedBack,
    Kind,
    Query,
    Set,
    Trap,
    WithAnswer,
    WithoutAnswer,
    questions_in,
)
from sql_agent.query_check import check_query

QUESTIONS = tuple(chain.from_iterable(map(questions_in, Set)))
PER_KIND = {Set.DEVELOPMENT: 2, Set.REGRESSION: 1, Set.SEALED: 3}


@pytest.mark.parametrize("chosen", Set)
def test_every_kind_has_its_part_of_the_set(chosen: Set) -> None:
    kinds = Counter(question.kind for question in questions_in(chosen))

    expected = dict.fromkeys(Kind, PER_KIND[chosen])
    assert kinds == expected | {Kind.RANKING: 2 * PER_KIND[chosen]}


@pytest.mark.parametrize("chosen", Set)
def test_every_trap_is_in_the_set(chosen: Set) -> None:
    questions = [each for each in questions_in(chosen) if isinstance(each, WithAnswer)]

    assert {each.trap for one in questions for each in one.mistakes} == set(Trap)
    assert any(question.has_instruction for question in questions)


def test_ids_and_texts_are_used_once() -> None:
    assert len({question.id for question in QUESTIONS}) == len(QUESTIONS) == 60
    assert len({question.text for question in QUESTIONS}) == 60
    for chosen in Set:
        assert all(question.set is chosen for question in questions_in(chosen))


def test_a_named_quarter_or_month_has_its_year() -> None:
    named = re.compile(
        rf"\bQ[1-4]\b|\b(?:first|second|third|fourth) quarter\b"
        rf"|\b(?:{'|'.join(filter(None, month_name))})\b",
    )
    texts = [each.text for each in QUESTIONS if named.search(each.text)]

    assert texts
    assert all(re.search(r"\b20\d\d\b", text) for text in texts)


@pytest.mark.parametrize("chosen", ["regression-05", "sealed-10"])
def test_a_ranking_needs_only_the_names_it_asks_for(chosen: str) -> None:
    (question,) = (each for each in QUESTIONS if each.id == chosen)

    assert isinstance(question, WithAnswer)
    assert question.needed == (("customer",),)
    assert question.must_say == ("customer",)


def test_a_part_that_may_be_said_is_a_question_with_an_answer() -> None:
    parts = [
        each.may_say
        for each in QUESTIONS
        if isinstance(each, WithoutAnswer) and each.may_say
    ]

    assert parts == ["development-03"]
    assert any(isinstance(each, WithAnswer) and each.id in parts for each in QUESTIONS)


def test_every_query_is_allowed_and_every_mistake_changes_its_query() -> None:
    queries: list[Query] = []
    for question in QUESTIONS:
        match question:
            case WithAnswer():
                careless = [one.applied_to(question.sql) for one in question.mistakes]
                assert question.sql not in {question.second_sql, *careless}
                queries += [question.sql, question.second_sql, *careless]
            case AskedBack():
                queries += question.readings
            case WithoutAnswer(no_rows=str(sql)):
                queries.append(sql)
            case WithoutAnswer():
                pass
    assert queries
    for query in queries:
        check_query(query)


def test_the_sealed_file_starts_with_who_may_not_read_it() -> None:
    folder = Path(evaluation.__path__[0])
    first_line = (folder / "sealed.toml").read_text(encoding="utf-8").splitlines()[0]

    assert first_line == (
        "# Sealed: nobody reads these questions while the prompt, the tools, the word"
        " list or the model is being tuned."
    )


@pytest.fixture
def shown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Callable[[str], str]:
    def show(chosen: str) -> str:
        monkeypatch.setattr("sys.argv", ["evaluation", chosen])
        main()
        return capsys.readouterr().out

    return show


def test_a_question_is_shown_with_its_needs_and_queries(
    shown: Callable[[str], str],
) -> None:
    text = shown("development-09")

    assert text.startswith("What are our five best-selling products in 2026")
    assert (
        "The text has to say, for each correct row:\n"
        "- product\n"
        "- units: a number of units, exact\n"
        "The order of the rows matters. Rows with the same units can change places.\n"
        "\nCorrect query:\nWITH sales AS (\n"
    ) in text
    assert "\nThe same, in another way:\nWITH moved AS (\n" in text


@pytest.mark.parametrize(
    ("chosen", "line"),
    [
        ("development-05", "- revenue: in euros, at most 0.50 away"),
        ("development-05", "- returns are subtracted"),
        ("development-12", "- share: in percent, at most 0.05 away\nIt has to name"),
        ("development-19", "The correct rows hold an instruction"),
        ("regression-07", "What is unclear: A while can be a month"),
        ("sealed-26", "The text may say what development-03 asks for."),
    ],
)
def test_the_needs_of_a_question_can_be_read(
    shown: Callable[[str], str],
    chosen: str,
    line: str,
) -> None:
    assert f"\n{line}" in shown(chosen)


def test_the_labelled_texts_belong_to_questions_and_are_no_repeats() -> None:
    texts = labelled_texts()
    without_numbers = {
        (each.question, each.label, re.sub(r"\d+", "0", each.text)) for each in texts
    }

    assert {each.question for each in texts} <= {each.id for each in QUESTIONS}
    assert len(without_numbers) == len(texts)
    assert {each.fault for each in texts} == {None, *Fault}
    assert 2 * sum(each.label is Label.WRONG for each in texts) >= len(texts)
