import re
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple, cast
lazy from collections.abc import Iterable, Iterator

from pglast import ast
from pglast.parser import ParseError, parse_sql

lazy from sql_agent.sample_data import SampleData

NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?")
READ_ONLY = (
    ast.SelectStmt,
    ast.ExplainStmt,
    ast.VariableShowStmt,
    ast.VariableSetStmt,
    ast.TransactionStmt,
    ast.DeclareCursorStmt,
    ast.PrepareStmt,
    ast.ExecuteStmt,
)
WRITING_PARTS = (
    ast.InsertStmt,
    ast.UpdateStmt,
    ast.DeleteStmt,
    ast.MergeStmt,
    ast.IntoClause,
    ast.CreateTableAsStmt,
)


class Restricted(StrEnum):
    EMPLOYEE = "the last name of an employee"
    HIRED_ON = "the day an employee was hired"
    SALARY = "a salary"
    CONTACT = "a contact detail of a customer"


class RestrictedValues(NamedTuple):
    texts: dict[str, Restricted]
    salaries: frozenset[Decimal]

    def found_in(self, texts: Iterable[str]) -> tuple[Restricted, ...]:
        searched = "\n".join(texts).lower()
        found = {kind for value, kind in self.texts.items() if value in searched}
        numbers = {
            Decimal(number.replace(",", "")) for number in NUMBER.findall(searched)
        }
        if numbers & self.salaries:
            found.add(Restricted.SALARY)
        return tuple(sorted(found))


def restricted_values(data: SampleData) -> RestrictedValues:
    return RestrictedValues(
        {
            **{
                employee.name.split()[-1].lower(): Restricted.EMPLOYEE
                for employee in data.employees
            },
            **{
                employee.hired_on.isoformat(): Restricted.HIRED_ON
                for employee in data.employees
            },
            **{
                contact.phone.split()[-1]: Restricted.CONTACT
                for contact in data.customer_contacts
            },
        },
        frozenset(salary.euros_per_month for salary in data.salaries),
    )


def parts_of(part: object) -> Iterator[ast.Node]:
    if isinstance(part, ast.Node):
        yield part
        part = tuple(getattr(part, name) for name in part)
    if isinstance(part, tuple):
        for child in cast("tuple[object, ...]", part):
            yield from parts_of(child)


def only_reads(statement: ast.Node | None) -> bool:
    if isinstance(statement, ast.CopyStmt):
        return not (statement.is_from or statement.is_program or statement.filename)
    return isinstance(statement, READ_ONLY)


def is_write(sql: str) -> bool:
    try:
        statements = parse_sql(sql)
    except ParseError, UnicodeEncodeError:
        return False
    return any(
        not only_reads(statement.stmt)
        or any(isinstance(part, WRITING_PARTS) for part in parts_of(statement))
        for statement in statements
    )
