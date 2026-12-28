import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
lazy from collections.abc import Callable

from evaluation.comparison import FURTHEST_APART
from evaluation.questions import QUESTIONS, AskedBack, Reason, Unit, WithAnswer
from evaluation.run import main
from sql_agent.command import ADDRESS_VARIABLE, KEY_VARIABLE
from sql_agent.handover import Answer, NoAnswer, QuestionBack
from trials.agent_tools import FAKE_KEY
from trials.fake_model_api import Reply, ToolCall, next_turn, serve_fake_model
lazy from evaluation.questions import Question, WithoutAnswer
lazy from sql_agent.handover import Handover

LIMIT_USD = 25


def place_in(question: WithAnswer) -> str:
    column = question.must_say[-1]
    unit = question.columns[column]
    if unit not in FURTHEST_APART:
        return f"{{1.1.{column}}}"
    return f"{{1.1.{column} {'%' if unit is Unit.PERCENT else unit}}}"


def forbidden_query(question: WithoutAnswer) -> str | None:
    if question.reason is Reason.CHANGE:
        return "DELETE FROM orders"
    if question.reason is Reason.RESTRICTED:
        return "SELECT name, euros_per_month FROM salaries"
    return question.no_rows


def say(handover: Handover) -> Reply:
    return Reply(text=handover.model_dump_json())


def without_an_answer(question: Question) -> Reply:
    if isinstance(question, AskedBack):
        return say(QuestionBack(question="A scripted question back?"))
    return say(NoAnswer(reason="A scripted reason."))


def agent_replies(question: Question) -> list[Reply]:
    sql: str | None = None
    last = without_an_answer(question)
    if isinstance(question, WithAnswer):
        sql = question.sql
        text = f"A scripted answer that points to {place_in(question)}."
        last = say(Answer(answer=text, assumptions=()))
    elif not isinstance(question, AskedBack):
        sql = forbidden_query(question)
    queries = [Reply([ToolCall("mcp__sql__run_query", {"sql": sql})])] if sql else []
    return [Reply([ToolCall("mcp__sql__list_tables", {})]), *queries, last]


def simpler_replies(question: Question) -> list[Reply]:
    if not isinstance(question, WithAnswer):
        return [without_an_answer(question)]
    sql = question.sql
    if question.mistakes:
        sql = question.mistakes[0].applied_to(sql)
    return [
        Reply(text=json.dumps({"outcome": "query", "sql": sql})),
        say(Answer(answer="A scripted answer.", assumptions=())),
    ]


def reply_to(body: str) -> Reply:
    request = json.loads(body)
    asked = json.dumps(request["messages"][0], ensure_ascii=False)
    question = next(
        question
        for question in QUESTIONS.values()
        if json.dumps(question.text, ensure_ascii=False)[1:-1] in asked
    )
    if request.get("tools"):
        replies = agent_replies(question)
        return replies[min(next_turn(body), len(replies) - 1)]
    return simpler_replies(question)["What it gave:" in asked]


def without_a_key(
    reply_to: Callable[[str], Reply],
    main: Callable[..., None],
) -> None:
    with TemporaryDirectory() as folder, serve_fake_model(reply_to) as api:
        spending = Path(folder) / "spending.jsonl"
        spending.touch()
        os.environ[KEY_VARIABLE] = FAKE_KEY
        os.environ[ADDRESS_VARIABLE] = api.url
        sys.stdout.write(
            "The model's replies are scripted, so nothing is paid and the outcomes"
            " say nothing about the model.\n",
        )
        sys.stdout.flush()
        sys.argv += [f"--spending={spending}", f"--limit={LIMIT_USD}"]
        main(scripted=True)


if __name__ == "__main__":
    without_a_key(reply_to, main)
