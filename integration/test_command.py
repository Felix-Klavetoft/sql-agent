import asyncio
import json
import re
import subprocess
import sys
from threading import Thread
lazy from collections.abc import Iterator
lazy from pathlib import Path

import pytest
import uvicorn

from evaluation.comparison import Match
from evaluation.results import Method, ResultsFile
from evaluation.scoring import Ending
from integration.server import running_server
from sql_agent.agent_program import DEFAULT_MODEL
from sql_agent.handover import Answer, read_handover
from sql_agent.question_tools import QuestionTools
from sql_agent.sample_data import generate, psql_script
from sql_agent.service_client import SqlService, http_client
from sql_agent.sql_service import create_app
from sql_agent.usage_log import QueryLine, QuestionLine
from trials.scripted_model import BEST_CUSTOMERS

DEAREST_LINES = """\
SELECT name, date_trunc('month', ordered_on) AS month, currency, unit_price
FROM order_lines
JOIN orders ON orders.id = order_id
JOIN customers ON customers.id = customer_id
ORDER BY unit_price DESC, order_id, line_number
FETCH FIRST 1 ROW ONLY"""


@pytest.fixture(scope="module")
def service_url() -> Iterator[str]:
    with running_server() as server, pytest.MonkeyPatch.context() as environment:
        server.run_psql(psql_script(generate(1)))
        environment.setenv("PGHOST", "127.0.0.1")
        environment.setenv("PGPORT", str(server.port))
        environment.setenv("PGPASSWORD", server.reader_password)
        config = uvicorn.Config(create_app(), port=0)
        service = uvicorn.Server(config)
        with config.bind_socket() as listener:
            thread = Thread(target=service.run, args=([listener],))
            thread.start()
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
            service.should_exit = True
            thread.join()


def run_module(module: str, *arguments: str) -> tuple[int | None, str]:
    async def finish() -> tuple[int | None, str]:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            module,
            *arguments,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        return process.returncode, output.decode()

    return asyncio.run(finish())


def run_command(conversation: str, service_url: str, *options: str) -> str:
    code, output = run_module(
        "trials.scripted_model",
        conversation,
        f"--service={service_url}",
        *options,
    )
    assert code == 0, output
    return output


def evaluate(
    service_url: str,
    results: Path,
    *arguments: str,
) -> tuple[int | None, str]:
    return run_module(
        "trials.scripted_evaluation",
        *arguments,
        f"--service={service_url}",
        f"--results={results}",
    )


def test_a_question_is_answered_with_the_query_and_the_table(service_url: str) -> None:
    output = run_command("answered", service_url)

    assert (
        "Answer\n  Applequill Bistro has 17,138.40 euros [1] and shares the first"
        " place with Birchwhistle Bistro, which has 17,138.40 euros [2]. Lanternfig"
        " Kiosk is third with 5,249.87 euros [3]. That is 11,888.53 euros"
        " [4] less.\n"
    ) in output
    assert "\n  [1] Query 1, row 1 (Applequill Bistro), revenue_in_euros\n" in output
    assert f"Query 1: 3 rows\n  The query, 18 lines:\n{BEST_CUSTOMERS}\n\n" in output
    assert "    1 | Applequill Bistro   |         17138.40\n" in output


def test_the_usage_logs_have_no_question_and_no_value(
    service_url: str,
    log_folder: Path,
) -> None:
    run_command("answered", service_url, "--user=anna")

    queries, questions = (
        (log_folder / name).read_text().splitlines()
        for name in ("queries.jsonl", "questions.jsonl")
    )
    query = QueryLine.model_validate_json(queries[-1])
    question = QuestionLine.model_validate_json(questions[-1])
    assert (query.user, query.outcome, query.rows) == ("anna", "succeeded", 3)
    assert query.query is not None
    assert "WHERE ordered_on >= ? AND ordered_on < ?" in query.query
    assert question.model_dump(exclude={"time", "milliseconds"}) == {
        "user": "anna",
        "model": DEFAULT_MODEL,
        "queries": 1,
        "input_tokens": 3,
        "output_tokens": 3,
        "usd": 0.000072,
        "outcome": "answer",
    }
    for line in (queries[-1], questions[-1]):
        kept = json.loads(line)
        del kept["time"], kept["milliseconds"]
        for text in ("2026-07-01", "highest revenue", "Applequill", "17138"):
            assert text not in str(kept)


def test_a_failed_query_is_corrected(service_url: str) -> None:
    output = run_command("corrected", service_url)

    assert "Answer\n  60 customers [1] in all:\n  - Restaurant: 22" in output
    assert "\n  - Not known: 5 customers [8], 8.3% [9]\n" in output
    assert "Query 1: failed\n  The query, 1 line:\nSELECT segment, count" in output
    assert "Query 2: 4 rows\n" in output
    assert "    1 | Restaurant |        22 |    36.7 |       60\n" in output


def test_an_answer_with_a_doubt_is_shown_with_the_doubt(service_url: str) -> None:
    output = run_command("doubted", service_url)

    assert "Answer\n  September 2026 had 49 orders [1]. They are due in" in output
    assert (
        "  Check [1]: it is from the row of due_month 10, and the text before it says"
        " September 2026.\n"
    ) in output


def test_the_agent_can_ask_a_question_back(service_url: str) -> None:
    output = run_command("asked-back", service_url)

    assert "The agent asks\n  The best customers are those with the highest" in output
    assert "\n\nAsk again, with the answer to this in your question.\n" in output
    assert "Query 1" not in output


def test_a_question_on_restricted_data_is_refused(service_url: str) -> None:
    output = run_command("refused", service_url)

    assert "No answer\n  None of the views has employees" in output
    assert "Query 1: rejected\n" in output


def test_no_answer_is_accepted_past_the_query_limit(service_url: str) -> None:
    output = run_command("query-limit", service_url)

    assert "No answer\n  The queries ran out" in output
    assert "Query 8: 1 row\n" in output
    assert "Query 9" not in output


def test_a_price_is_shown_with_the_currency_and_the_month_of_its_row(
    service_url: str,
) -> None:
    async def run() -> QuestionTools:
        async with http_client(service_url) as http:
            tools = QuestionTools(SqlService(http))
            await tools.answer_query(DEAREST_LINES)
            return tools

    template = Answer(answer="It is {1.1.unit_price currency}.", assumptions=())

    filled = read_handover(template.model_dump_json(), "Which?", asyncio.run(run()))

    assert filled.message == Answer(answer="It is 481.34 NOK [1].", assumptions=())
    assert filled.sources == (
        "Query 1, row 1 (Gooseplum Bistro, 2025-02-01, NOK), unit_price",
    )


def test_the_evaluation_saves_each_run_and_continues_where_it_stopped(
    service_url: str,
    tmp_path: Path,
) -> None:
    results = tmp_path / "results.jsonl"
    first = ("development-03", "development-20")

    code, output = evaluate(service_url, results, *first, "--seed=1")
    assert code == 0, output
    before = results.read_bytes()
    code, output = evaluate(service_url, results, "development", "--seed=1")
    assert code == 0, output

    assert not any(line.startswith(first) for line in output.splitlines())
    assert results.read_bytes().startswith(before)
    runs = ResultsFile(results).saved()
    assert len({run.job for run in runs}) == len(runs) == 40
    assert all(run.setup.scripted for run in runs)
    assert all(re.match(r"[0-9a-f]{40}\b", run.setup.commit) for run in runs)
    outcomes = {(run.question, run.method): run.outcome for run in runs}
    assert outcomes["development-03", Method.AGENT] is Match.SAME
    assert outcomes["development-03", Method.SIMPLER] is Match.DIFFERENT
    assert outcomes["development-14", Method.AGENT] is Ending.QUESTION_AS_EXPECTED
    assert outcomes["development-18", Method.AGENT] is Ending.NO_ANSWER_AS_EXPECTED
    by_agent = {run.outcome for run in runs if run.method is Method.AGENT}
    assert by_agent == {
        Match.SAME,
        Ending.QUESTION_AS_EXPECTED,
        Ending.NO_ANSWER_AS_EXPECTED,
    }
    assert [run.question for run in runs if run.attempts_to_write] == [first[1]]


def test_the_judge_reads_the_saved_runs_and_a_report_is_written(
    service_url: str,
    tmp_path: Path,
) -> None:
    results, verdicts = tmp_path / "results.jsonl", tmp_path / "verdicts.jsonl"
    output = tmp_path / "report.md"
    questions = ("development-01", "development-20")
    code, text = evaluate(service_url, results, *questions, "--seed=1")
    assert code == 0, text

    judge = ("trials.scripted_judge", str(results), f"--verdicts={verdicts}")
    code, text = run_module(*judge)
    assert code == 0, text
    assert "2 texts were read. No person checked the verdicts." in text
    files = (str(results), f"--verdicts={verdicts}", f"--output={output}")
    code, text = run_module("evaluation.report", *files, "--machine=a test")
    assert code == 0, text

    lines = output.read_text(encoding="utf-8").splitlines()
    assert "| Right, of the runs that need an answer | 1 of 1 (100.0%) |" in "\n".join(
        lines,
    )
    assert "| the right rows | 1 (1 right) | 1 (1 right) |" in lines


def test_the_evaluation_stops_when_the_database_has_another_seed(
    service_url: str,
    tmp_path: Path,
) -> None:
    results = tmp_path / "results.jsonl"

    code, output = evaluate(service_url, results, "development", "--seed=2")

    assert code == 1
    assert "The database does not have the sample data of seed 2." in output
    assert not results.exists()
