import asyncio
import json
import subprocess
from hashlib import sha256
from pathlib import Path

import httpx2
from claude_agent_sdk import __version__

from evaluation.results import Setup
from sql_agent.agent import EFFORT, INSTRUCTIONS
from sql_agent.question_tools import WORD_LIST, QuestionTools
from sql_agent.service_client import SqlService

ROOT = Path(__file__).parents[1]
CODE = ("src", "evaluation", "database", "pyproject.toml", "uv.lock")


class NoCommitError(Exception):
    pass


async def git(*arguments: str) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        "git",
        *arguments,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    output, _ = await process.communicate()
    return process.returncode, output.decode().strip()


async def commit() -> str:
    code, name = await git("rev-parse", "HEAD")
    if code != 0:
        message = "The evaluation has to run in a Git checkout, to name its version."
        raise NoCommitError(message)
    code, _ = await git("diff", "--quiet", "HEAD", "--", *CODE)
    return f"{name} with changes" if code else name


def instructions(model: str) -> str:
    tools = QuestionTools(SqlService(httpx2.AsyncClient())).as_list()
    parts = [
        INSTRUCTIONS,
        *(f"{tool.name} {tool.description} {tool.input_schema}" for tool in tools),
        WORD_LIST,
        (ROOT / "database" / "3-views.sql").read_text(encoding="utf-8"),
        model,
        EFFORT,
    ]
    return sha256(json.dumps(parts).encode()).hexdigest()


async def setup_of(model: str, seed: int, *, scripted: bool) -> Setup:
    return Setup(
        commit=await commit(),
        instructions=instructions(model),
        sdk=__version__,
        model=model,
        effort=EFFORT,
        seed=seed,
        scripted=scripted,
    )
