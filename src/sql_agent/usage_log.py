import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
lazy from datetime import datetime

from pglast import ast
from pglast.parser import scan
from pydantic import BaseModel
lazy from pglast.parser import Token

from sql_agent.query_check import (
    COMMENTS,
    FUNCTIONS,
    SCHEMA,
    TYPES,
    VIEWS,
    QueryRejectedError,
    parse,
)
from sql_agent.whole_lines import add_lines

FOLDER_VARIABLE = "SQL_AGENT_LOG_FOLDER"
LOGS = ("questions", "queries")
OWN_FOLDER = Path.home() / ".sql-agent"
KNOWN_NAMES = frozenset(
    {SCHEMA, *VIEWS, *FUNCTIONS.names, *TYPES.names}.union(*VIEWS.values()),
)
BOOLEANS = frozenset({"TRUE_P", "FALSE_P"})
SYMBOLS = frozenset("()[]{},;.:+-*/<>=~!@#%^&|`?")

type Part = ast.Node | str | int | tuple[Part, ...] | None

logger = logging.getLogger(__name__)


class QueryLine(BaseModel):
    time: datetime
    user: str
    query: str | None
    milliseconds: int
    rows: int | None
    outcome: Literal["succeeded", "rejected", "failed", "timed_out", "not_run"]
    sqlstate: str | None


class QuestionLine(BaseModel):
    time: datetime
    user: str
    model: str
    milliseconds: int
    queries: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    usd: float | None = None
    outcome: Literal["answer", "question", "no_answer", "stopped"]


@dataclass(frozen=True)
class UsageLog:
    name: str
    max_bytes: int = 10_000_000

    def write(self, line: QueryLine | QuestionLine) -> None:
        path, earlier = files_of(self.name)
        text = line.model_dump_json().encode() + b"\n"
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size + len(text) > self.max_bytes:
                path.replace(earlier)
            add_lines(path, text)
        except OSError as error:
            logger.warning("the usage log cannot be written: %s", error.strerror)


def files_of(log: str) -> tuple[Path, Path]:
    folder = Path(os.environ.get(FOLDER_VARIABLE) or OWN_FOLDER)
    return folder / f"{log}.jsonl", folder / f"{log}.old.jsonl"


def log_files() -> list[Path]:
    return [path for log in LOGS for path in files_of(log)]


def without_values(sql: str) -> str | None:
    try:
        statement = parse(sql)
    except QueryRejectedError:
        return None
    names_in_query = names_in(statement)
    written: list[str] = []
    names: dict[str, str] = {}
    end = 0
    for token in scan(sql):
        if token.name in COMMENTS:
            continue
        gap = " " if written and token.start > end else ""
        word = sql[token.start : token.end + 1]
        is_name = token.name == "IDENT" or word.lower() in names_in_query
        written.append(gap + without_value(token, word, names, is_name=is_name))
        end = token.end + 1
    return "".join(written)


def names_in(statement: ast.Node) -> frozenset[str]:
    names: set[str] = set()
    parts: list[Part] = [statement]
    while parts:
        match parts.pop():
            case ast.A_Const():
                pass
            case ast.Node() as node:
                parts += (getattr(node, field) for field in node)
            case tuple() as several:
                parts += several
            case str(name):
                names.add(name)
            case _:
                pass
    return frozenset(names)


def without_value(
    token: Token,
    word: str,
    names: dict[str, str],
    *,
    is_name: bool,
) -> str:
    if SYMBOLS.issuperset(word):
        return word
    is_keyword = token.kind != "NO_KEYWORD"
    if token.name in BOOLEANS or not (is_keyword or token.name == "IDENT"):
        return "?"
    if not is_name or word.lower() in KNOWN_NAMES:
        return word
    return names.setdefault(word, f"name{len(names) + 1}")
