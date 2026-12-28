import argparse
import asyncio
import json
import sys
from functools import cache
from pathlib import Path

from evaluation.paid_work import NotMeasuredError
from evaluation.questions import QUESTIONS, Model, WithAnswer
from evaluation.runner import check_seed, rows_of
from sql_agent.service_client import ServiceError, SqlService, http_client

PATH = Path(__file__).with_name("correct_rows.jsonl")

type Row = dict[str, str | None]


class CorrectRows(Model):
    question: str
    seed: int
    rows: tuple[Row, ...]


@cache
def saved_rows() -> tuple[CorrectRows, ...]:
    lines = PATH.read_text(encoding="utf-8").splitlines()
    return tuple(map(CorrectRows.model_validate_json, lines))


def rows_for(question: str, seed: int) -> tuple[Row, ...]:
    for each in saved_rows():
        if (each.question, each.seed) == (question, seed):
            return each.rows
    message = (
        f"No correct rows are saved for {question} with seed {seed}. Save them with"
        f" python -m evaluation.correct_rows --seed {seed}."
    )
    raise NotMeasuredError(message)


async def rows_in_database(seed: int, address: str) -> list[CorrectRows]:
    async with http_client(address) as http:
        service = SqlService(http)
        await check_seed(seed, service)
        found: list[CorrectRows] = []
        for question in QUESTIONS.values():
            if not isinstance(question, WithAnswer):
                continue
            result = await rows_of(question.sql, service)
            names = [column.name for column in result.columns]
            rows = tuple(dict(zip(names, row, strict=True)) for row in result.rows)
            found.append(CorrectRows(question=question.id, seed=seed, rows=rows))
        return found


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.correct_rows",
        description="Save the rows of each correct query, for the judge.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        required=True,
        help="the seed of the sample data in the database",
    )
    parser.add_argument(
        "--service",
        default="http://127.0.0.1:8000",
        help="the address of the SQL service (default: %(default)s)",
    )
    given = parser.parse_args()
    try:
        found = asyncio.run(rows_in_database(given.seed, given.service))
    except (NotMeasuredError, ServiceError) as error:
        sys.exit(str(error))
    kept = [each for each in saved_rows() if each.seed != given.seed]
    saved = sorted([*kept, *found], key=lambda each: (each.seed, each.question))
    lines = [json.dumps(each.model_dump(), ensure_ascii=False) for each in saved]
    PATH.write_text("\n".join([*lines, ""]), encoding="utf-8")


if __name__ == "__main__":
    main()
