import re
from dataclasses import dataclass
from enum import Enum, auto
from functools import cached_property, lru_cache
from itertools import chain, islice
from types import MappingProxyType
from typing import NamedTuple
lazy from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

from pglast import ast
from pglast.enums import A_Expr_Kind, SubLinkType
from pglast.parser import ParseError, parse_sql

from sql_agent.query_check import (
    MAX_COLUMNS,
    SCHEMA,
    VIEWS,
    implied_name,
    text_of,
)

DIGIT = re.compile(r"\d")
PERIOD_FUNCTIONS = frozenset({"extract", "date_part", "date_trunc"})
PERIOD_PARTS = MappingProxyType(
    {
        "year": "year",
        "isoyear": "year",
        "yyyy": "year",
        "quarter": "quarter",
        "q": "quarter",
        "month": "month",
        "mm": "month",
        "yyyy-mm": "month",
        "week": "week",
        "iw": "week",
        "day": "day",
        "dd": "day",
    },
)
YEAR_FIRST = ("yyyy-", "iyyy-")
OTHER_PART = "another part"
OF_ONE_VALUE = frozenset({"abs", "ceil", "floor", "round", "trunc"})
OF_SEVERAL_ROWS = frozenset(
    {"avg", "lag", "lead", "max", "min", "percentile_cont", "sum"},
)


class Measure(Enum):
    NUMBER = auto()
    PRICE = auto()
    RATE = auto()
    EUROS = auto()
    UNKNOWN = auto()


class OneRow(Enum):
    NAME = auto()
    DATE = auto()


CONVERSIONS = ((Measure.PRICE, Measure.RATE), (Measure.RATE, Measure.PRICE))


class Origin(NamedTuple):
    part: str | None = None
    measure: Measure = Measure.NUMBER
    is_of_several_rows: bool = False
    one_row: OneRow | None = None


UNKNOWN = Origin(measure=Measure.UNKNOWN)
VIEW_COLUMNS = MappingProxyType(
    {
        "name": Origin(one_row=OneRow.NAME),
        "ordered_on": Origin("day", one_row=OneRow.DATE),
        "returned_on": Origin("day", one_row=OneRow.DATE),
        "month": Origin("month", one_row=OneRow.DATE),
        "unit_price": Origin(measure=Measure.PRICE),
        "euros": Origin(measure=Measure.RATE),
    },
)

type Outputs = tuple[tuple[str, Origin], ...]


@dataclass(frozen=True)
class Relation:
    name: str
    outputs: Outputs

    @cached_property
    def origins(self) -> Mapping[str, Collection[Origin]]:
        found: dict[str, set[Origin]] = {}
        for name, origin in self.outputs:
            found.setdefault(name, set()).add(origin)
        return found


class Scope(NamedTuple):
    relations: tuple[Relation, ...] = ()
    with_queries: Mapping[str, Outputs] = MappingProxyType({})
    outer: Scope | None = None


def joined(origins: Iterable[Origin]) -> Origin:
    every = tuple(origins)
    parts = {origin.part for origin in every} - {None}
    measures = {origin.measure for origin in every} - {Measure.NUMBER}
    first, *others = measures or {Measure.NUMBER}
    of_one_row = {origin.one_row for origin in every}
    return Origin(
        parts.pop() if len(parts) == 1 else None,
        Measure.UNKNOWN if others else first,
        any(origin.is_of_several_rows for origin in every),
        of_one_row.pop() if len(of_one_row) == 1 else None,
    )


def product(first: Measure, second: Measure) -> Measure:
    if first is Measure.NUMBER:
        return second
    if second is Measure.NUMBER:
        return first
    return Measure.EUROS if (first, second) in CONVERSIONS else Measure.UNKNOWN


def quotient(first: Measure, second: Measure) -> Measure:
    if second is Measure.NUMBER:
        return first
    is_ratio = first == second != Measure.UNKNOWN
    return Measure.NUMBER if is_ratio else Measure.UNKNOWN


def of_view(view: str) -> Outputs:
    return tuple(
        (name, VIEW_COLUMNS.get(name, Origin())) for name in VIEWS.get(view, ())
    )


def renamed(outputs: Outputs, names: Sequence[ast.Node] | None) -> Outputs:
    new = text_of(names)
    old = tuple(name for name, _ in outputs)[len(new) :]
    return tuple(
        (name, origin)
        for name, (_, origin) in zip((*new, *old), outputs, strict=False)
    )


def outputs_of(statement: ast.Node | None, outer: Scope) -> Outputs:
    if not isinstance(statement, ast.SelectStmt):
        return ()
    with_queries = dict(outer.with_queries)
    scope = Scope((), with_queries, outer)
    for query in (statement.withClause and statement.withClause.ctes) or ():
        found = outputs_of(query.ctequery, scope)
        with_queries[query.ctename or ""] = renamed(found, query.aliascolnames)
    if statement.larg and statement.rarg:
        first, second = (outputs_of(s, scope) for s in (statement.larg, statement.rarg))
        return tuple(
            (name, joined((origin, other)))
            for (name, origin), (_, other) in zip(first, second, strict=False)
        )
    relations = chain.from_iterable(
        relations_of(item, scope) for item in statement.fromClause or ()
    )
    scope = scope._replace(relations=tuple(relations))
    targets = statement.targetList or ()
    found = chain.from_iterable(target_outputs(one, scope) for one in targets)
    outputs = tuple(islice(found, MAX_COLUMNS))
    if outer.outer and any(star_of(target) is not None for target in targets):
        return tuple((name, origin._replace(one_row=None)) for name, origin in outputs)
    return outputs


def star_of(target: ast.ResTarget) -> tuple[str, ...] | None:
    match target.val:
        case ast.ColumnRef(fields=(*names, ast.A_Star())):
            return text_of(names)
        case _:
            return None


def relations_of(item: ast.Node | None, scope: Scope) -> Iterator[Relation]:
    match item:
        case ast.JoinExpr():
            yield from relations_of(item.larg, scope)
            yield from relations_of(item.rarg, scope)
            return
        case ast.RangeSubselect():
            name, outputs = "", outputs_of(item.subquery, scope)
        case ast.RangeVar():
            name = item.relname or ""
            is_with_query = item.schemaname is None and name in scope.with_queries
            is_view = item.schemaname in {None, SCHEMA}
            view = of_view(name) if is_view else ()
            outputs = scope.with_queries[name] if is_with_query else view
        case _:
            return
    if alias := item.alias:
        name, outputs = alias.aliasname or "", renamed(outputs, alias.colnames)
    yield Relation(name, outputs)


def target_outputs(
    target: ast.ResTarget,
    scope: Scope,
) -> Iterable[tuple[str, Origin]]:
    names = star_of(target)
    if names is None:
        name = target.name or implied_name(target.val) or ""
        return ((name, origin_of(target.val, scope)),)
    level: Scope | None = scope
    while level:
        found = [
            relation.outputs
            for relation in level.relations
            if not names or relation.name == names[-1]
        ]
        if found:
            return chain.from_iterable(found)
        level = level.outer
    return ()


def column(names: tuple[str, ...], scope: Scope | None) -> Origin:
    while scope:
        found = [
            origin
            for relation in scope.relations
            if len(names) == 1 or relation.name == names[-2]
            for origin in relation.origins.get(names[-1], ())
        ]
        if found:
            return joined(found)
        scope = scope.outer
    return UNKNOWN


def choices(node: ast.Node) -> Sequence[ast.Node | None]:
    match node:
        case ast.TypeCast():
            return (node.arg,)
        case ast.A_Expr(kind=A_Expr_Kind.AEXPR_NULLIF, lexpr=ast.Node() as value):
            return (value,)
        case ast.CoalesceExpr() | ast.MinMaxExpr():
            return node.args or ()
        case ast.CaseExpr():
            return (*(when.result for when in node.args or ()), node.defresult)
        case _:
            return ()


def origin_of(node: ast.Node | None, scope: Scope) -> Origin:
    match node:
        case None | ast.A_Const():
            return Origin()
        case ast.ColumnRef():
            return column(text_of(node.fields), scope)
        case ast.SubLink(subLinkType=SubLinkType.EXPR_SUBLINK):
            return joined(o for _, o in outputs_of(node.subselect, scope)[:1])
        case ast.A_Expr(kind=A_Expr_Kind.AEXPR_OP):
            return of_operator(node, scope)
        case ast.FuncCall():
            return of_function(node, scope)
        case _:
            return joined(origin_of(one, scope) for one in choices(node))


def of_operator(node: ast.A_Expr, scope: Scope) -> Origin:
    first, second = (
        origin_of(side if isinstance(side, ast.Node) else None, scope).measure
        for side in (node.lexpr, node.rexpr)
    )
    match text_of(node.name)[-1]:
        case "+" | "-":
            return joined((Origin(measure=first), Origin(measure=second)))
        case "*":
            return Origin(measure=product(first, second))
        case "/":
            return Origin(measure=quotient(first, second))
        case _:
            return Origin()


def of_function(node: ast.FuncCall, scope: Scope) -> Origin:
    name = text_of(node.funcname)[-1]
    values = node.args or ()
    if name in PERIOD_FUNCTIONS:
        origin = in_part(*values[1::-1], scope=scope)
        return origin if name == "date_trunc" else origin._replace(one_row=None)
    if name == "to_char":
        return in_part(*values[:2], scope=scope)
    if node.agg_within_group:
        values = [by.node for by in node.agg_order or ()]
    value = joined(origin_of(one, scope) for one in values[:1])
    if name in OF_SEVERAL_ROWS:
        return value._replace(is_of_several_rows=True, one_row=None)
    return value if name in OF_ONE_VALUE else Origin()


def in_part(day: ast.Node, part: ast.Node | None = None, *, scope: Scope) -> Origin:
    origin = origin_of(day, scope)._replace(part=None, measure=Measure.NUMBER)
    match part:
        case ast.A_Const(val=ast.String(sval=str(name))) if not DIGIT.search(name):
            return origin._replace(part=part_in(name))
        case _:
            return origin._replace(one_row=None)


def part_in(pattern: str) -> str | None:
    written = pattern.lower().replace("fm", "").replace('"', "").strip()
    other = OTHER_PART if written.startswith(YEAR_FIRST) else None
    return PERIOD_PARTS.get(written, other)


@lru_cache
def column_origins(sql: str, names: tuple[str, ...]) -> tuple[Origin, ...]:
    try:
        outputs = outputs_of(parse_sql(sql)[0].stmt, Scope())
    except ParseError, RecursionError, IndexError:
        outputs = ()
    if tuple(name for name, _ in outputs) == names:
        return tuple(origin for _, origin in outputs)
    found = dict(outputs)
    return tuple(found.get(name, UNKNOWN) for name in names)
