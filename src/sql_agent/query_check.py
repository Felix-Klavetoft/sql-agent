import re
import sys
from dataclasses import dataclass, replace
from itertools import chain, repeat
from types import MappingProxyType
from typing import NamedTuple, NewType
lazy from collections.abc import Container, Iterable, Iterator, Mapping, Sequence

from pglast import ast
from pglast.enums import (
    FRAMEOPTION_EXCLUDE_CURRENT_ROW,
    A_Expr_Kind,
    CoercionForm,
    CTEMaterialize,
    JoinType,
    LimitOption,
    SetOperation,
    SortByDir,
    SubLinkType,
)
from pglast.parser import ParseError, parse_sql, scan

SCHEMA = "reporting"
VIEWS = MappingProxyType(
    {
        "customers": ("id", "name", "country", "segment", "note"),
        "products": ("id", "name", "product_group"),
        "exchange_rates": ("currency", "month", "euros"),
        "orders": ("id", "customer_id", "ordered_on", "currency"),
        "order_lines": (
            "order_id",
            "line_number",
            "product_id",
            "quantity",
            "unit_price",
        ),
        "returns": ("id", "order_id", "line_number", "returned_on", "quantity"),
    },
)


class Allowed(NamedTuple):
    what: str
    names: tuple[str, ...]


FUNCTIONS = Allowed(
    "function",
    (
        "abs",
        "avg",
        "ceil",
        "count",
        "date_part",
        "date_trunc",
        "dense_rank",
        "extract",
        "floor",
        "lag",
        "lead",
        "lower",
        "max",
        "min",
        "percentile_cont",
        "rank",
        "round",
        "row_number",
        "sum",
        "to_char",
        "trunc",
        "upper",
    ),
)
OPERATORS = Allowed(
    "operator",
    (
        "=",
        "<>",
        "<",
        "<=",
        ">",
        ">=",
        "+",
        "-",
        "*",
        "/",
        "%",
        "||",
        "~~",
        "!~~",
        "~~*",
        "!~~*",
        "BETWEEN",
        "NOT BETWEEN",
    ),
)
TYPES = Allowed(
    "type",
    (
        "bool",
        "date",
        "float8",
        "int4",
        "int8",
        "interval",
        "numeric",
        "text",
        "timestamp",
    ),
)
MAX_CHARACTERS = 5_000
MAX_WEIGHT = 50_000
DIGITS_OF_A_HEAVY_EXPONENT = len(str(MAX_WEIGHT)) + 1
COLUMN_WEIGHT = 10
EXPONENT = re.compile(r"[\s+-]*[\d_.]+[eE][+-]?([\d_]+)\s*", re.ASCII)
DATE_PARTS_IN_DIGITS = re.compile(
    r"(FM)?(YYYY|IYYY|MM|DD|IW|WW|Q){1,3}",
    re.ASCII | re.IGNORECASE,
)
PASSES_TEXT_ON = frozenset({"lag", "lead", "lower", "max", "min", "upper"})
TOO_HEAVY = (
    "The query does too much for each row. Its length counts with each calculated"
    " column written out in every place that uses it, and each number with all of"
    f" its digits, and that is more than {MAX_WEIGHT} characters."
    " Use each calculated column in fewer places."
)
NOT_A_NUMBER = (
    "Text from || or to_char cannot be cast to numeric."
    " extract gives a part of a date as a number."
)
DECIMALS = "The number of decimals in round and trunc has to be a constant."
UNREADABLE_CHARACTER = "The query has a character that PostgreSQL cannot read."
COMMENTS = frozenset({"SQL_COMMENT", "C_COMMENT"})
SEMICOLON = "ASCII_59"


class Kind(NamedTuple):
    parts: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    values: Mapping[str, Container[object]] = MappingProxyType({})


CLAUSES: Mapping[type[ast.Node], Kind] = MappingProxyType(
    {
        ast.RawStmt: Kind(read=("stmt", "stmt_location", "stmt_len")),
        ast.SelectStmt: Kind(
            read=(
                "distinctClause",
                "targetList",
                "fromClause",
                "whereClause",
                "groupClause",
                "havingClause",
                "windowClause",
                "sortClause",
                "limitOffset",
                "limitCount",
                "withClause",
                "all",
                "larg",
                "rarg",
            ),
            values={
                "limitOption": {
                    LimitOption.LIMIT_OPTION_DEFAULT,
                    LimitOption.LIMIT_OPTION_COUNT,
                    LimitOption.LIMIT_OPTION_WITH_TIES,
                },
                "op": {
                    SetOperation.SETOP_NONE,
                    SetOperation.SETOP_UNION,
                    SetOperation.SETOP_INTERSECT,
                    SetOperation.SETOP_EXCEPT,
                },
            },
        ),
        ast.WithClause: Kind(read=("ctes",)),
        ast.CommonTableExpr: Kind(
            read=("ctename", "aliascolnames", "ctequery"),
            values={
                "ctematerialized": {
                    CTEMaterialize.CTEMaterializeDefault,
                    CTEMaterialize.CTEMaterializeAlways,
                    CTEMaterialize.CTEMaterializeNever,
                },
            },
        ),
        ast.RangeVar: Kind(
            read=("schemaname", "relname", "alias"),
            values={"inh": {True}, "relpersistence": {"p"}},
        ),
        ast.RangeSubselect: Kind(read=("subquery", "alias")),
        ast.JoinExpr: Kind(
            read=("larg", "rarg", "usingClause", "quals"),
            values={
                "jointype": {
                    JoinType.JOIN_INNER,
                    JoinType.JOIN_LEFT,
                    JoinType.JOIN_FULL,
                    JoinType.JOIN_RIGHT,
                },
            },
        ),
        ast.Alias: Kind(read=("aliasname", "colnames")),
        ast.ResTarget: Kind(read=("name", "val")),
    },
)
EXPRESSIONS: Mapping[type[ast.Node], Kind] = MappingProxyType(
    {
        ast.A_Const: Kind(parts=("val",), read=("isnull",)),
        ast.Boolean: Kind(read=("boolval",)),
        ast.Float: Kind(read=("fval",)),
        ast.Integer: Kind(read=("ival",)),
        ast.String: Kind(read=("sval",)),
        ast.A_Expr: Kind(
            parts=("lexpr", "rexpr"),
            read=("name",),
            values={
                "kind": {
                    A_Expr_Kind.AEXPR_OP,
                    A_Expr_Kind.AEXPR_DISTINCT,
                    A_Expr_Kind.AEXPR_NOT_DISTINCT,
                    A_Expr_Kind.AEXPR_NULLIF,
                    A_Expr_Kind.AEXPR_IN,
                    A_Expr_Kind.AEXPR_LIKE,
                    A_Expr_Kind.AEXPR_ILIKE,
                    A_Expr_Kind.AEXPR_BETWEEN,
                    A_Expr_Kind.AEXPR_NOT_BETWEEN,
                },
            },
        ),
        ast.BoolExpr: Kind(parts=("args",), read=("boolop",)),
        ast.CaseExpr: Kind(parts=("arg", "args", "defresult")),
        ast.CaseWhen: Kind(parts=("expr", "result")),
        ast.CoalesceExpr: Kind(parts=("args",)),
        ast.ColumnRef: Kind(read=("fields",)),
        ast.FuncCall: Kind(
            parts=("args", "agg_order", "agg_filter", "over"),
            read=("funcname", "agg_within_group", "agg_star", "agg_distinct"),
            values={
                "funcformat": {
                    CoercionForm.COERCE_EXPLICIT_CALL,
                    CoercionForm.COERCE_SQL_SYNTAX,
                },
            },
        ),
        ast.MinMaxExpr: Kind(parts=("args",), read=("op",)),
        ast.NullTest: Kind(parts=("arg",), read=("nulltesttype",)),
        ast.RowExpr: Kind(
            parts=("args",),
            values={"row_format": {CoercionForm.COERCE_IMPLICIT_CAST}},
        ),
        ast.SortBy: Kind(
            parts=("node",),
            read=("sortby_nulls",),
            values={
                "sortby_dir": {
                    SortByDir.SORTBY_DEFAULT,
                    SortByDir.SORTBY_ASC,
                    SortByDir.SORTBY_DESC,
                },
            },
        ),
        ast.SubLink: Kind(
            parts=("testexpr",),
            read=("operName", "subselect"),
            values={
                "subLinkType": {
                    SubLinkType.EXISTS_SUBLINK,
                    SubLinkType.ALL_SUBLINK,
                    SubLinkType.ANY_SUBLINK,
                    SubLinkType.EXPR_SUBLINK,
                },
            },
        ),
        ast.TypeCast: Kind(parts=("arg", "typeName")),
        ast.TypeName: Kind(
            parts=("typmods",),
            read=("names",),
            values={"typemod": {-1}},
        ),
        ast.WindowDef: Kind(
            parts=("partitionClause", "orderClause", "startOffset", "endOffset"),
            read=("name", "refname"),
            values={"frameOptions": range(FRAMEOPTION_EXCLUDE_CURRENT_ROW)},
        ),
    },
)
POSITIONS = frozenset({"location", "rexpr_list_start", "rexpr_list_end"})
DESCRIPTIONS = MappingProxyType(
    {
        "A_ArrayExpr": "An array",
        "A_Indirection": "A field or an element taken from an expression",
        "GroupingSet": "GROUPING SETS, ROLLUP or CUBE",
        "RangeFunction": "A function in FROM",
        "SQLValueFunction": "A value such as current_date or current_user",
        "frameOptions": "EXCLUDE in a window",
        "intoClause": "INTO",
        "isNatural": "NATURAL JOIN",
        "lateral": "LATERAL",
        "lockingClause": "FOR UPDATE or another row lock",
        "recursive": "WITH RECURSIVE",
        "sortby_dir": "USING in ORDER BY",
        "subLinkType": "ARRAY with a subquery",
        "valuesLists": "VALUES",
    },
)
VIEWS_HELP = (
    "The views and their columns are: "
    + ", ".join(f"{view} ({', '.join(columns)})" for view, columns in VIEWS.items())
    + "."
)

type Columns = tuple[Column, ...]
CheckedQuery = NewType("CheckedQuery", str)


class QueryRejectedError(Exception):
    pass


class Size(NamedTuple):
    weight: int
    is_joined_text: bool = False


class Column(NamedTuple):
    name: str | None
    size: Size


class Reading(NamedTuple):
    columns: Columns
    weight: int = 0


class Relation(NamedTuple):
    names: frozenset[tuple[str, ...]]
    columns: Columns


class Source(NamedTuple):
    relations: tuple[Relation, ...] = ()
    columns: Columns = ()
    weight: int = 0


NOTHING = Source()


@dataclass(frozen=True)
class Scope:
    source: Source = NOTHING
    outer: Scope | None = None
    with_queries: Mapping[str, Reading] = MappingProxyType({})

    def levels(self) -> Iterator[Scope]:
        scope: Scope | None = self
        while scope:
            yield scope
            scope = scope.outer

    def named(self, name: tuple[str, ...]) -> tuple[Relation, ...]:
        for level in self.levels():
            if found := tuple(r for r in level.source.relations if name in r.names):
                return found
        return ()

    def column(self, relation: tuple[str, ...], column: str) -> Size | None:
        if relation:
            relations = self.named(relation)
        else:
            relations = tuple(
                r for level in self.levels() for r in level.source.relations
            )
        sizes = [size for r in relations for size in sizes_of(column, r.columns)]
        return largest(sizes) if sizes else None


def place(node: ast.Node | None) -> str:
    location: int | None = getattr(node, "location", None)
    return "" if location is None or location < 0 else f" at character {location + 1}"


def text_of(names: Sequence[ast.Node] | None) -> tuple[str, ...]:
    return tuple(n.sval or "" for n in names or () if isinstance(n, ast.String))


def require_listed(
    names: Sequence[ast.Node] | None,
    allowed: Allowed,
    node: ast.Node,
) -> None:
    match text_of(names):
        case ("pg_catalog", name) | (name,) if name in allowed.names:
            return
        case _:
            message = (
                f"The {allowed.what}{place(node)} is not allowed."
                f" These are allowed: {', '.join(allowed.names)}."
            )
            raise QueryRejectedError(message)


def require_known(
    node: ast.Node | None,
    kinds: Mapping[type[ast.Node], Kind],
) -> Kind:
    kind = None if node is None else kinds.get(type(node))
    unknown = unknown_field(node, kind) if node and kind else type(node).__name__
    if kind is None or unknown:
        what = DESCRIPTIONS.get(unknown or "", "This part of the query")
        message = f"{what}{place(node)} is not allowed."
        raise QueryRejectedError(message)
    return kind


def unknown_field(node: ast.Node, kind: Kind) -> str | None:
    known = {*kind.parts, *kind.read, *POSITIONS}
    for field in node:
        value = getattr(node, field)
        if field in kind.values:
            if value not in kind.values[field]:
                return field
        elif field not in known and value:
            return field
    return None


def largest(sizes: Sequence[Size]) -> Size:
    return Size(
        max(size.weight for size in sizes),
        any(size.is_joined_text for size in sizes),
    )


def sizes_of(name: str, columns: Columns) -> list[Size]:
    return [column.size for column in columns if column.name == name]


def renamed(columns: Columns, names: Sequence[str]) -> Columns:
    if not names:
        return columns
    names_or_none = chain(names, repeat(None))
    return tuple(
        Column(name, column.size)
        for name, column in zip(names_or_none, columns, strict=False)
    )


def united(left: Columns, right: Columns) -> Columns:
    return tuple(
        Column(one.name, largest((one.size, other.size)))
        for one, other in zip(left, right, strict=False)
    )


def read_query(statement: ast.Node | None, outer: Scope) -> Reading:
    if not isinstance(statement, ast.SelectStmt):
        message = "Only SELECT is allowed, also inside WITH."
        raise QueryRejectedError(message)
    require_known(statement, CLAUSES)
    scope = read_with(statement.withClause, Scope(NOTHING, outer, outer.with_queries))
    if statement.op == SetOperation.SETOP_NONE:
        found = (read_from_item(item, scope) for item in statement.fromClause or ())
        scope = replace(scope, source=side_by_side(found))
        columns = tuple(
            column
            for target in statement.targetList or ()
            for column in read_target(target, scope)
        )
        weight = scope.source.weight + sum(column.size.weight for column in columns)
    else:
        left = read_query(statement.larg, scope)
        right = read_query(statement.rarg, scope)
        columns = united(left.columns, right.columns)
        weight = left.weight + right.weight
    for part in (
        statement.whereClause,
        statement.havingClause,
        statement.windowClause,
        statement.limitOffset,
        statement.limitCount,
    ):
        weight += check(part, scope).weight
    results = replace(
        scope,
        source=Source((Relation(frozenset(), columns),)),
        outer=scope,
    )
    for part in (
        *(statement.distinctClause or ()),
        *(statement.groupClause or ()),
        *(statement.sortClause or ()),
    ):
        key = part.node if isinstance(part, ast.SortBy) else part
        place_in = results if isinstance(key, ast.ColumnRef) else scope
        weight += check(part, place_in).weight
    if weight > MAX_WEIGHT:
        raise QueryRejectedError(TOO_HEAVY)
    return Reading(columns, weight)


def read_with(clause: ast.WithClause | None, scope: Scope) -> Scope:
    if clause is None:
        return scope
    require_known(clause, CLAUSES)
    for query in clause.ctes or ():
        require_known(query, CLAUSES)
        read = read_query(query.ctequery, scope)
        columns = renamed(read.columns, text_of(query.aliascolnames))
        read = read._replace(columns=columns)
        with_queries = {**scope.with_queries, query.ctename or "": read}
        scope = replace(scope, with_queries=with_queries)
    return scope


def side_by_side(items: Iterable[Source]) -> Source:
    all_items = NOTHING
    for found in items:
        taken = {name for relation in all_items.relations for name in relation.names}
        if any(relation.names & taken for relation in found.relations):
            message = (
                "Two relations in FROM have the same name. Give each its own alias."
            )
            raise QueryRejectedError(message)
        all_items = Source(
            all_items.relations + found.relations,
            all_items.columns + found.columns,
            all_items.weight + found.weight,
        )
    return all_items


def read_from_item(item: ast.Node | None, scope: Scope) -> Source:
    require_known(item, CLAUSES)
    match item:
        case ast.JoinExpr():
            return read_join(item, scope)
        case ast.RangeSubselect():
            read = read_query(item.subquery, scope)
            relation = with_alias(Relation(frozenset(), read.columns), item.alias)
            return Source((relation,), relation.columns, read.weight)
        case ast.RangeVar():
            return read_relation(item, scope)
        case _:
            message = "This part of FROM is not allowed."
            raise QueryRejectedError(message)


def read_join(join: ast.JoinExpr, scope: Scope) -> Source:
    sides = [read_from_item(side, scope) for side in (join.larg, join.rarg)]
    both = side_by_side(sides)
    shared: Columns = ()
    weight = both.weight + check(join.quals, replace(scope, source=both)).weight
    for name in text_of(join.usingClause):
        sizes = [sizes_of(name, side.columns) for side in sides]
        if not all(sizes):
            raise no_such_column(join)
        compared = [largest(each) for each in sizes]
        shared += (Column(name, largest(compared)),)
        weight += 1 + sum(size.weight for size in compared)
    names = {column.name for column in shared}
    others = (column for column in both.columns if column.name not in names)
    return Source(both.relations, (*shared, *others), weight)


def read_relation(item: ast.RangeVar, scope: Scope) -> Source:
    name = item.relname or ""
    if item.schemaname is None and name in scope.with_queries:
        names = frozenset({(name,)})
        read = scope.with_queries[name]
    elif item.schemaname in {None, SCHEMA} and name in VIEWS:
        names = frozenset({(name,), (SCHEMA, name)})
        read = Reading(tuple(Column(n, Size(COLUMN_WEIGHT)) for n in VIEWS[name]))
    else:
        message = f"There is no such view{place(item)}. {VIEWS_HELP}"
        raise QueryRejectedError(message)
    relation = with_alias(Relation(names, read.columns), item.alias)
    return Source((relation,), relation.columns, read.weight)


def with_alias(relation: Relation, alias: ast.Alias | None) -> Relation:
    if alias is None:
        return relation
    require_known(alias, CLAUSES)
    columns = renamed(relation.columns, text_of(alias.colnames))
    return Relation(frozenset({(alias.aliasname or "",)}), columns)


def read_target(target: ast.ResTarget, scope: Scope) -> Columns:
    require_known(target, CLAUSES)
    match target.val:
        case ast.ColumnRef(fields=(*_, ast.A_Star())):
            name = text_of(target.val.fields)
            relations = scope.named(name) if name else scope.source.relations
            if not relations:
                raise no_such_column(target.val)
            if name:
                return tuple(column for r in relations for column in r.columns)
            return scope.source.columns
        case _:
            size = check(target.val, scope)
            return (Column(target.name or implied_name(target.val), size),)


def implied_name(value: ast.Node | None) -> str | None:
    match value:
        case ast.ColumnRef():
            return text_of(value.fields)[-1]
        case ast.FuncCall():
            return text_of(value.funcname)[-1]
        case ast.TypeCast():
            return implied_name(value.arg)
        case _:
            return None


def check(part: ast.Node | Sequence[ast.Node] | None, scope: Scope) -> Size:
    if part is None:
        return Size(0)
    if not isinstance(part, ast.Node):
        sizes = [check(each, scope) for each in part]
        return Size(
            sum(size.weight for size in sizes),
            any(size.is_joined_text for size in sizes),
        )
    kind = require_known(part, EXPRESSIONS)
    parts = {field: check(getattr(part, field), scope) for field in kind.parts}
    size = check_itself(part, scope)
    weight = size.weight + sum(each.weight for each in parts.values())
    joined = any(each.is_joined_text for each in parts.values())
    match part:
        case ast.A_Expr():
            weight += (times_read(part) - 1) * parts["lexpr"].weight
            is_nullif = part.kind == A_Expr_Kind.AEXPR_NULLIF
            joined = text_of(part.name)[-1] == "||" or (joined and is_nullif)
        case ast.FuncCall():
            name = text_of(part.funcname)[-1]
            joined = (name == "to_char" and not gives_digits(part)) or (
                joined and name in PASSES_TEXT_ON
            )
        case ast.TypeCast(typeName=ast.TypeName(names=names)):
            type_name = text_of(names)[-1]
            if joined and type_name == "numeric":
                raise QueryRejectedError(NOT_A_NUMBER)
            joined = joined and type_name == "text"
        case _:
            joined = joined or size.is_joined_text
    return Size(weight, joined)


def times_read(node: ast.A_Expr) -> int:
    match node:
        case ast.A_Expr(
            kind=A_Expr_Kind.AEXPR_IN
            | A_Expr_Kind.AEXPR_BETWEEN
            | A_Expr_Kind.AEXPR_NOT_BETWEEN,
            rexpr=tuple(values),
        ):
            return len(values)
        case _:
            return 1


def check_itself(node: ast.Node, scope: Scope) -> Size:
    match node:
        case ast.ColumnRef():
            names = text_of(node.fields)
            if len(names) != len(node.fields or ()):
                message = f"A whole row as a value{place(node)} is not allowed."
                raise QueryRejectedError(message)
            size = scope.column(names[:-1], names[-1])
            if size is None:
                raise no_such_column(node)
            return size
        case ast.String(sval=text) | ast.Float(fval=text):
            return Size(written_out(text or ""))
        case ast.FuncCall():
            require_listed(node.funcname, FUNCTIONS, node)
            return Size(1 + decimals(node))
        case ast.TypeName():
            require_listed(node.names, TYPES, node)
            return Size(1 + sum(constant(each) or 0 for each in node.typmods or ()))
        case ast.A_Expr():
            require_listed(node.name, OPERATORS, node)
        case ast.SubLink():
            if node.operName:
                require_listed(node.operName, OPERATORS, node)
            read = read_query(node.subselect, scope)
            joined = any(column.size.is_joined_text for column in read.columns)
            return Size(read.weight, joined)
        case _:
            pass
    return Size(1)


def written_out(text: str) -> int:
    number = EXPONENT.fullmatch(text)
    exponent = number[1].replace("_", "").lstrip("0") if number else ""
    return len(text) + int(exponent[:DIGITS_OF_A_HEAVY_EXPONENT] or 0)


def constant(node: ast.Node) -> int | None:
    match node:
        case ast.A_Const(val=ast.Integer(ival=number)):
            return abs(number or 0)
        case _:
            return None


def decimals(call: ast.FuncCall) -> int:
    match text_of(call.funcname)[-1], call.args:
        case "round" | "trunc", (_, number):
            if (count := constant(number)) is None:
                raise QueryRejectedError(DECIMALS)
            return count
        case _:
            return 0


def gives_digits(to_char: ast.FuncCall) -> bool:
    match to_char.args:
        case (_, ast.A_Const(val=ast.String(sval=str(form)))):
            return DATE_PARTS_IN_DIGITS.fullmatch(form) is not None
        case _:
            return False


def no_such_column(node: ast.Node) -> QueryRejectedError:
    return QueryRejectedError(
        f"There is no such column{place(node)} in what the query reads there."
        f" Give a calculated column a name with AS. {VIEWS_HELP}",
    )


def parse(sql: str) -> ast.RawStmt:
    if len(sql) > MAX_CHARACTERS:
        message = f"The query is longer than {MAX_CHARACTERS} characters."
        raise QueryRejectedError(message)
    if "\0" in sql:
        raise QueryRejectedError(UNREADABLE_CHARACTER)
    try:
        statements = parse_sql(sql)
    except UnicodeEncodeError:
        raise QueryRejectedError(UNREADABLE_CHARACTER) from None
    except ParseError as error:
        position = error.args[1] if len(error.args) > 1 else None
        where = f" at character {position + 1}" if isinstance(position, int) else ""
        message = f"The query is not SQL that PostgreSQL can read{where}."
        raise QueryRejectedError(message) from None
    if len(statements) != 1:
        message = "Send exactly one statement."
        raise QueryRejectedError(message)
    first = next(token for token in scan(sql) if token.name not in COMMENTS)
    if first.name == SEMICOLON:
        message = "The query starts with a semicolon. Remove it."
        raise QueryRejectedError(message)
    return statements[0]


def check_query(sql: str) -> CheckedQuery:
    try:
        statement = parse(sql)
        require_known(statement, CLAUSES)
        read_query(statement.stmt, Scope())
    except RecursionError:
        message = "The query has too many levels inside each other."
        raise QueryRejectedError(message) from None
    return CheckedQuery(sql)


def main() -> None:
    try:
        check_query(sys.stdin.read())
    except QueryRejectedError as error:
        sys.exit(f"rejected: {error}")
    sys.stdout.write("accepted\n")


if __name__ == "__main__":
    main()
