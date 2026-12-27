import platform
import sys
from dataclasses import dataclass

import pglast
from pglast import ast
from pglast.parser import ParseError, get_postgresql_version, parse_sql
from pglast.visitors import Visitor, referenced_relations

VIEWS = frozenset(
    {"reporting.customers", "reporting.products", "reporting.revenue"},
)
FUNCTIONS = frozenset(
    {
        "avg",
        "count",
        "date_trunc",
        "max",
        "min",
        "pg_catalog.extract",
        "rank",
        "round",
        "sum",
    },
)
OPERATORS = frozenset(
    {"=", "<>", "<", "<=", ">", ">=", "+", "-", "*", "/", "~~", "BETWEEN"},
)
TYPES = frozenset({"date", "text", "pg_catalog.interval", "pg_catalog.numeric"})
NODES = (
    ast.A_Const,
    ast.A_Expr,
    ast.A_Star,
    ast.Alias,
    ast.BoolExpr,
    ast.CaseExpr,
    ast.CaseWhen,
    ast.CoalesceExpr,
    ast.ColumnRef,
    ast.CommonTableExpr,
    ast.Float,
    ast.FuncCall,
    ast.Integer,
    ast.JoinExpr,
    ast.NullTest,
    ast.RangeSubselect,
    ast.RangeVar,
    ast.RawStmt,
    ast.ResTarget,
    ast.SelectStmt,
    ast.SortBy,
    ast.String,
    ast.SubLink,
    ast.TypeCast,
    ast.TypeName,
    ast.WindowDef,
    ast.WithClause,
)


@dataclass(frozen=True)
class Case:
    purpose: str
    sql: str
    rejection: str | None = None


CASES = (
    Case("filter and sort", "SELECT name FROM reporting.customers ORDER BY name"),
    Case(
        "join and sum",
        "SELECT c.name, sum(r.amount) FROM reporting.revenue r"
        " JOIN reporting.customers c ON c.id = r.customer_id GROUP BY c.name",
    ),
    Case(
        "period",
        "SELECT sum(amount) FROM reporting.revenue"
        " WHERE day >= DATE '2026-07-01' AND day < DATE '2026-10-01'",
    ),
    Case(
        "two quarters compared in WITH",
        "WITH quarters AS (SELECT customer_id, extract(quarter FROM day) AS quarter,"
        " sum(amount) AS total FROM reporting.revenue GROUP BY 1, 2)"
        " SELECT a.customer_id, b.total - a.total AS change FROM quarters a"
        " JOIN quarters b ON b.customer_id = a.customer_id"
        " WHERE a.quarter = 2 AND b.quarter = 3 ORDER BY change LIMIT 10",
    ),
    Case(
        "ranking",
        "SELECT name, rank() OVER (ORDER BY amount DESC) FROM reporting.revenue",
    ),
    Case(
        "share",
        "SELECT round(100.0 * amount / sum(amount) OVER (), 1) FROM reporting.revenue",
    ),
    Case(
        "missing values",
        "SELECT CASE WHEN amount IS NULL THEN 0 ELSE coalesce(amount, 0) END"
        " FROM reporting.revenue",
    ),
    Case(
        "customers without orders",
        "SELECT name FROM reporting.customers c WHERE NOT EXISTS"
        " (SELECT 1 FROM reporting.revenue r WHERE r.customer_id = c.id)",
    ),
    Case(
        "forbidden words in a text",
        "SELECT name FROM reporting.customers WHERE name = 'DROP TABLE x; --'",
    ),
    Case(
        "function written as a column",
        "SELECT r.row_to_json FROM reporting.revenue r",
    ),
    Case("nothing", "", "0 statements"),
    Case("two statements", "SELECT 1; DROP TABLE reporting.revenue", "2 statements"),
    Case("unfinished query", "SELECT FROM WHERE", 'syntax error at or near "WHERE"'),
    Case("write", "DELETE FROM reporting.revenue", "DeleteStmt"),
    Case(
        "write inside WITH",
        "WITH gone AS (DELETE FROM reporting.revenue RETURNING *) SELECT * FROM gone",
        "DeleteStmt, ReturningClause",
    ),
    Case(
        "new table",
        "SELECT * INTO reporting.revenue FROM reporting.customers",
        "IntoClause",
    ),
    Case(
        "row lock",
        "SELECT * FROM reporting.revenue FOR UPDATE",
        "LockingClause",
    ),
    Case(
        "program on the server",
        "COPY reporting.revenue TO PROGRAM 'cat'",
        "CopyStmt",
    ),
    Case(
        "change of a limit",
        "SET statement_timeout = 0",
        "VariableSetStmt",
    ),
    Case("code block", "DO 'BEGIN END'", "DefElem, DoStmt"),
    Case(
        "restricted table",
        "SELECT * FROM private.salaries",
        "relation private.salaries",
    ),
    Case(
        "restricted table in a subquery",
        "SELECT name FROM reporting.customers"
        " WHERE id IN (SELECT id FROM private.employees)",
        "relation private.employees",
    ),
    Case(
        "restricted table behind a WITH name from another level",
        "SELECT * FROM (WITH employees AS (SELECT 1) SELECT * FROM employees) x,"
        " employees",
        "relation employees",
    ),
    Case(
        "system table",
        "SELECT rolname FROM pg_catalog.pg_roles",
        "relation pg_catalog.pg_roles",
    ),
    Case(
        "server file",
        "SELECT pg_read_file('/etc/passwd')",
        "function pg_read_file",
    ),
    Case(
        "function name in escaped letters",
        'SELECT U&"\\0070g_sleep"(60)',
        "function pg_sleep",
    ),
    Case(
        "function in place of a table",
        "SELECT * FROM generate_series(1, 1000000000)",
        "RangeFunction, function generate_series",
    ),
    Case(
        "table looked up through a type",
        "SELECT 'private.salaries'::regclass",
        "type regclass",
    ),
    Case(
        "operator from another schema",
        "SELECT 1 OPERATOR(other.+) 1",
        "operator other.+",
    ),
    Case("current user", "SELECT current_user", "SQLValueFunction"),
    Case(
        "endless recursion",
        "WITH RECURSIVE n AS (SELECT 1 UNION ALL SELECT * FROM n) SELECT * FROM n",
        "WITH RECURSIVE",
    ),
    Case(
        "IGNORE NULLS, new in PostgreSQL 19",
        "SELECT lag(amount) IGNORE NULLS OVER (ORDER BY day) FROM reporting.revenue",
        'syntax error at or near "NULLS"',
    ),
)


def dotted(names: tuple[ast.Node, ...] | None) -> str:
    parts = [name.sval for name in names or () if isinstance(name, ast.String)]
    return ".".join(part or "" for part in parts)


def every_node(statements: tuple[ast.Node, ...]) -> list[ast.Node]:
    nodes: list[ast.Node] = []
    visitor = Visitor()
    visitor.visit = lambda _ancestors, node: nodes.append(node)
    visitor(statements)
    return nodes


def finding(node: ast.Node) -> str | None:
    match node:
        case ast.FuncCall() if (name := dotted(node.funcname)) not in FUNCTIONS:
            return f"function {name}"
        case ast.A_Expr() if (name := dotted(node.name)) not in OPERATORS:
            return f"operator {name}"
        case ast.TypeName() if (name := dotted(node.names)) not in TYPES:
            return f"type {name}"
        case ast.WithClause() if node.recursive:
            return "WITH RECURSIVE"
        case _ if not isinstance(node, NODES):
            return type(node).__name__
        case _:
            return None


def rejection(sql: str) -> str | None:
    try:
        statements = parse_sql(sql)
    except ParseError as error:
        return str(error.args[0])
    if len(statements) != 1:
        return f"{len(statements)} statements"
    findings = {finding(node) for node in every_node(statements)}
    findings |= {f"relation {name}" for name in referenced_relations(sql) - VIEWS}
    return ", ".join(sorted(found for found in findings if found)) or None


def write_queries() -> None:
    for case in CASES:
        try:
            parse_sql(case.sql)
            answer = "accepted"
        except ParseError:
            answer = "rejected"
        sys.stdout.write(f"{answer}\0{case.sql}\0")


def main() -> None:
    if sys.argv[1:] == ["--queries"]:
        write_queries()
        return
    grammar = ".".join(str(part) for part in get_postgresql_version())
    versions = f"Python {platform.python_version()}, pglast {pglast.__version__}"
    lines = [f"{versions}, PostgreSQL grammar {grammar}"]
    wrong: list[str] = []
    for case in CASES:
        answer = rejection(case.sql)
        verdict = "accepted" if answer is None else f"rejected ({answer})"
        lines.append(f"{case.purpose}: {verdict}")
        if answer != case.rejection:
            wrong.append(case.purpose)
    sys.stdout.write("\n".join(lines) + "\n")
    if wrong:
        sys.exit(f"not the expected answer: {', '.join(wrong)}")


if __name__ == "__main__":
    main()
