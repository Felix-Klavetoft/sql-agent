import re
from functools import lru_cache
from typing import NamedTuple
lazy from collections.abc import Iterator

from pglast import ast
from pglast.parser import ParseError, parse_sql

from sql_agent.query_check import implied_name, text_of

CAN_WRITE_A_HASH = re.compile("[90]|rn|eeee", re.IGNORECASE)
ANY_PATTERN = "9#"


class Overflow(NamedTuple):
    is_possible: bool = True
    certain_in: frozenset[str] = frozenset()


def nodes_in(tree: ast.Node | None) -> Iterator[ast.Node]:
    left: list[ast.Node | tuple[ast.Node, ...] | None] = [tree]
    while left:
        part = left.pop()
        if isinstance(part, ast.Node):
            yield part
            left += [getattr(part, field) for field in part]
        elif isinstance(part, tuple):
            left += part


def pattern_of(node: ast.Node | None) -> str:
    if not isinstance(node, ast.FuncCall) or text_of(node.funcname)[-1] != "to_char":
        return ""
    match node.args:
        case (_, ast.A_Const(val=ast.String(sval=str(pattern)))):
            return pattern
        case _:
            return ANY_PATTERN


@lru_cache
def overflow_in(sql: str) -> Overflow:
    try:
        statement = parse_sql(sql)[0].stmt
    except ParseError, RecursionError, IndexError:
        return Overflow()
    targets = getattr(statement, "targetList", None) or ()
    return Overflow(
        any(CAN_WRITE_A_HASH.search(pattern_of(node)) for node in nodes_in(statement)),
        frozenset(
            target.name or implied_name(target.val) or ""
            for target in targets
            if "#" not in (pattern_of(target.val) or "#")
        ),
    )
