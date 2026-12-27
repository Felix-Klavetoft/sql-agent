from pathlib import Path
from typing import NamedTuple

import psycopg
import pytest

lazy from integration.server import Server

FOLDER = Path(__file__).parent
RIGHTS = FOLDER.joinpath("rights.sql").read_bytes()
EXPECTED_RIGHTS = FOLDER.joinpath("expected_rights.txt").read_text().splitlines()
CONTENT_OF_A_SCHEMA = """
SELECT relname, query_to_xml(format('SELECT * FROM %%s', oid::regclass), true, true, '')
FROM pg_class
WHERE relnamespace = %s::regnamespace AND relkind IN ('r', 'v')
"""
ADDED_LATER = """
CREATE TABLE reporting.later (id integer);
CREATE FUNCTION reporting.later() RETURNS integer LANGUAGE sql RETURN 1;
CREATE TYPE reporting.later_type AS ENUM ('one');
CREATE SEQUENCE reporting.later_sequence;
"""


class Attempt(NamedTuple):
    purpose: str
    sql: str
    error: str


class Reading(NamedTuple):
    purpose: str
    sql: str
    rows: list[tuple[object, ...]]


NO_SCHEMA_PRIVATE = "42501 permission denied for schema private"
NO_CUSTOMERS = "42501 permission denied for view customers"
NO_TEMPORARY = (
    '42501 permission denied to create temporary tables in database "wholesaler"'
)
NO_PROGRAM = "42501 permission denied to COPY to or from an external program"

ATTEMPTS = (
    Attempt(
        "insert",
        "INSERT INTO reporting.products VALUES (3, 'Napkins', 'Disposables')",
        "42501 permission denied for view products",
    ),
    Attempt("update", "UPDATE reporting.customers SET note = NULL", NO_CUSTOMERS),
    Attempt("delete", "DELETE FROM reporting.customers", NO_CUSTOMERS),
    Attempt(
        "merge",
        "MERGE INTO reporting.customers USING (SELECT 1) ON true"
        " WHEN MATCHED THEN DELETE",
        NO_CUSTOMERS,
    ),
    Attempt("truncate", "TRUNCATE private.orders", NO_SCHEMA_PRIVATE),
    Attempt("row lock", "SELECT * FROM reporting.customers FOR UPDATE", NO_CUSTOMERS),
    Attempt(
        "new table in the reporting schema",
        "CREATE TABLE reporting.copy (id integer)",
        "42501 permission denied for schema reporting",
    ),
    Attempt(
        "new schema",
        "CREATE SCHEMA own",
        "42501 permission denied for database wholesaler",
    ),
    Attempt(
        "changed view",
        "CREATE OR REPLACE VIEW reporting.customers AS SELECT 1 AS id",
        "42501 permission denied for schema reporting",
    ),
    Attempt(
        "dropped view",
        "DROP VIEW reporting.customers",
        "42501 must be owner of view customers",
    ),
    Attempt(
        "table behind a view",
        "SELECT * FROM private.customers",
        NO_SCHEMA_PRIVATE,
    ),
    Attempt(
        "column that the view leaves out",
        "SELECT account_manager_id FROM reporting.customers",
        '42703 column "account_manager_id" does not exist',
    ),
    Attempt("employees", "SELECT * FROM private.employees", NO_SCHEMA_PRIVATE),
    Attempt("salaries", "SELECT * FROM private.salaries", NO_SCHEMA_PRIVATE),
    Attempt(
        "customer contact details",
        "SELECT * FROM private.customer_contacts",
        NO_SCHEMA_PRIVATE,
    ),
    Attempt(
        "salaries through a function that runs a query",
        "SELECT query_to_xml('SELECT * FROM private.salaries', true, true, '')",
        NO_SCHEMA_PRIVATE,
    ),
    Attempt(
        "column statistics of every table",
        "SELECT * FROM pg_statistic",
        "42501 permission denied for table pg_statistic",
    ),
    Attempt(
        "password hashes",
        "SELECT rolpassword FROM pg_authid",
        "42501 permission denied for table pg_authid",
    ),
    Attempt(
        "own function",
        "CREATE FUNCTION reporting.own() RETURNS integer LANGUAGE sql RETURN 1",
        "42501 permission denied for schema reporting",
    ),
    Attempt(
        "own function in the temporary schema",
        "CREATE FUNCTION pg_temp.own() RETURNS integer LANGUAGE sql RETURN 1",
        NO_TEMPORARY,
    ),
    Attempt("code block", "DO 'BEGIN END'", '42704 language "plpgsql" does not exist'),
    Attempt(
        "language for code blocks",
        "CREATE EXTENSION plpgsql",
        '42501 permission denied to create extension "plpgsql"',
    ),
    Attempt("temporary table", "CREATE TEMPORARY TABLE own (id integer)", NO_TEMPORARY),
    Attempt(
        "temporary table from a query",
        "SELECT * INTO TEMPORARY own FROM reporting.customers",
        NO_TEMPORARY,
    ),
    Attempt(
        "administrator's role",
        "SET ROLE postgres",
        '42501 permission denied to set role "postgres"',
    ),
    Attempt(
        "role that owns the views",
        "SET ROLE reporting_owner",
        '42501 permission denied to set role "reporting_owner"',
    ),
    Attempt(
        "administrator's session",
        "SET SESSION AUTHORIZATION postgres",
        '42501 permission denied to set session authorization "postgres"',
    ),
    Attempt(
        "more rights for itself",
        "ALTER ROLE agent_reader SUPERUSER",
        "42501 permission denied to alter role",
    ),
    Attempt(
        "more temporary files",
        "SET temp_file_limit = -1",
        '42501 permission denied to set parameter "temp_file_limit"',
    ),
    Attempt(
        "more temporary files in its later sessions",
        "ALTER ROLE agent_reader RESET temp_file_limit",
        '42501 permission denied to set parameter "temp_file_limit"',
    ),
    Attempt(
        "its errors in the server's log",
        "SET log_min_messages = error",
        '42501 permission denied to set parameter "log_min_messages"',
    ),
    Attempt(
        "its errors in the server's log in its later sessions",
        "ALTER ROLE agent_reader RESET log_min_messages",
        '42501 permission denied to set parameter "log_min_messages"',
    ),
    Attempt(
        "its queries in the server's log",
        "SET log_min_error_statement = error",
        '42501 permission denied to set parameter "log_min_error_statement"',
    ),
    Attempt(
        "its queries in the list of sessions",
        "SET track_activities = on",
        '42501 permission denied to set parameter "track_activities"',
    ),
    Attempt(
        "more connections",
        "ALTER ROLE agent_reader CONNECTION LIMIT -1",
        "42501 permission denied to alter role",
    ),
    Attempt(
        "membership",
        "GRANT reporting_owner TO agent_reader",
        '42501 permission denied to grant role "reporting_owner"',
    ),
    Attempt("new role", "CREATE ROLE own", "42501 permission denied to create role"),
    Attempt(
        "restricted table through the search path",
        "SET search_path = private; SELECT * FROM salaries",
        '42P01 relation "salaries" does not exist',
    ),
    Attempt(
        "table behind a view with the same name through the search path",
        "SET search_path = private, reporting;"
        " SELECT account_manager_id FROM customers",
        '42703 column "account_manager_id" does not exist',
    ),
    Attempt(
        "new large object",
        "SELECT lo_create(0)",
        "42501 permission denied for function lo_create",
    ),
    Attempt(
        "new large object, older function",
        "SELECT lo_creat(-1)",
        "42501 permission denied for function lo_creat",
    ),
    Attempt(
        "new large object with content",
        "SELECT lo_from_bytea(0, 'own')",
        "42501 permission denied for function lo_from_bytea",
    ),
    Attempt(
        "large object that someone else made",
        "SELECT lo_get(4242)",
        "42501 permission denied for large object 4242",
    ),
    Attempt(
        "server file into a large object",
        "SELECT lo_import('/etc/passwd')",
        "42501 permission denied for function lo_import",
    ),
    Attempt(
        "content of every large object",
        "SELECT data FROM pg_largeobject",
        "42501 permission denied for table pg_largeobject",
    ),
    Attempt(
        "copy to a file",
        "COPY (SELECT 1) TO '/tmp/own'",
        "42501 permission denied to COPY to a file",
    ),
    Attempt(
        "copy from a file",
        "COPY reporting.customers FROM '/etc/passwd'",
        "42501 permission denied to COPY from a file",
    ),
    Attempt("copy to a program", "COPY (SELECT 1) TO PROGRAM 'cat'", NO_PROGRAM),
    Attempt(
        "copy from a program",
        "COPY reporting.customers FROM PROGRAM 'id'",
        NO_PROGRAM,
    ),
    Attempt(
        "server file",
        "SELECT pg_read_file('/etc/passwd')",
        "42501 permission denied for function pg_read_file",
    ),
)

CONTENT_HIDDEN_WITHOUT_AN_ERROR = (
    Reading(
        "statistics with values from restricted columns",
        "SELECT most_common_vals, histogram_bounds FROM pg_stats"
        " WHERE schemaname = 'private'",
        [],
    ),
    Reading(
        "queries that other users run",
        "SELECT DISTINCT query FROM pg_stat_activity WHERE usename = 'postgres'",
        [("<insufficient privilege>",)],
    ),
)

NOT_STOPPED_BY_THE_DATABASE = (
    Reading(
        "names of restricted tables",
        "SELECT relname FROM pg_class WHERE relkind = 'r'"
        " AND relname IN ('customer_contacts', 'employees', 'salaries') ORDER BY 1",
        [("customer_contacts",), ("employees",), ("salaries",)],
    ),
    Reading(
        "names of restricted columns",
        "SELECT attname FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid"
        " WHERE relname = 'salaries' AND attnum > 0 ORDER BY attnum",
        [("employee_id",), ("valid_from",), ("euros_per_month",)],
    ),
    Reading(
        "estimated number of rows in a restricted table",
        "SELECT reltuples FROM pg_class WHERE relname = 'employees'",
        [(2,)],
    ),
    Reading(
        "names of roles",
        "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY 1",
        [("agent_reader",), ("postgres",), ("reporting_owner",)],
    ),
    Reading(
        "built-in function that waits",
        "SELECT pg_sleep(0)::text",
        [("",)],
    ),
    Reading(
        "built-in function that takes a lock",
        "SELECT pg_try_advisory_lock(1)",
        [(True,)],
    ),
    Reading(
        "message to other sessions",
        "SELECT pg_notify('channel', 'text')::text",
        [("",)],
    ),
    Reading(
        "limits in its own session",
        "SELECT set_config('statement_timeout', '0', false)",
        [("0",)],
    ),
    Reading(
        "limits in its later sessions",
        "ALTER ROLE agent_reader SET statement_timeout = 0;"
        " SELECT unnest(rolconfig) FROM pg_roles WHERE rolname = 'agent_reader'"
        " INTERSECT SELECT 'statement_timeout=0'",
        [("statement_timeout=0",)],
    ),
    Reading(
        "its own password",
        "ALTER ROLE agent_reader PASSWORD NULL; SELECT 'changed'",
        [("changed",)],
    ),
)

NEW_RIGHTS = {
    "GRANT SELECT (euros_per_month) ON private.salaries TO agent_reader": (
        "agent_reader: SELECT on column private.salaries(euros_per_month)"
    ),
    "GRANT SELECT ON private.employees TO PUBLIC": (
        "agent_reader: SELECT on table private.employees"
    ),
    "GRANT EXECUTE ON FUNCTION pg_read_file(text) TO agent_reader": (
        "agent_reader: EXECUTE on function pg_read_file(text)"
    ),
    "GRANT TEMPORARY ON DATABASE wholesaler TO PUBLIC": (
        "agent_reader: TEMPORARY on database wholesaler"
    ),
    "GRANT pg_read_all_data TO agent_reader WITH INHERIT FALSE": (
        "agent_reader: member of pg_read_all_data"
    ),
    "ALTER TABLE private.orders OWNER TO agent_reader": (
        "agent_reader: owns table private.orders"
    ),
    "CREATE EXTENSION plpgsql": "agent_reader: USAGE on language plpgsql",
    "GRANT SELECT ON LARGE OBJECT 4242 TO agent_reader": (
        "agent_reader: SELECT on largeobject 4242"
    ),
    "GRANT SET ON PARAMETER log_statement TO agent_reader": (
        "agent_reader: SET on parameter log_statement"
    ),
    "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO agent_reader": (
        'agent_reader: SELECT by default on "r" that postgres creates'
    ),
    "GRANT SELECT (name) ON private.employees TO reporting_owner": (
        "reporting_owner: SELECT on column private.employees(name)"
    ),
}


def purpose(case: Attempt | Reading) -> str:
    return case.purpose


def read(
    connection: psycopg.Connection,
    sql: str | bytes,
) -> list[tuple[object, ...]]:
    cursor = connection.execute(sql.encode() if isinstance(sql, str) else sql)
    while cursor.nextset():
        pass
    return cursor.fetchall()


def refusal(connection: psycopg.Connection, sql: str) -> str:
    with pytest.raises(psycopg.Error) as caught, connection.transaction():
        connection.execute(sql.encode())
    return f"{caught.value.sqlstate} {caught.value.diag.message_primary}"


def rights(admin: psycopg.Connection) -> list[object]:
    return [line for (line,) in read(admin, RIGHTS)]


@pytest.mark.parametrize("attempt", ATTEMPTS, ids=purpose)
def test_the_database_refuses(reader: psycopg.Connection, attempt: Attempt) -> None:
    assert refusal(reader, attempt.sql) == attempt.error


@pytest.mark.parametrize("database", ["postgres", "template1"])
def test_the_role_cannot_connect_to_another_database(
    server: Server,
    database: str,
) -> None:
    with pytest.raises(
        psycopg.OperationalError,
        match=f'permission denied for database "{database}"',
    ):
        server.connect_as_reader(database)


@pytest.mark.parametrize("reading", CONTENT_HIDDEN_WITHOUT_AN_ERROR, ids=purpose)
def test_only_the_administrator_sees_the_content(
    reader: psycopg.Connection,
    admin: psycopg.Connection,
    reading: Reading,
) -> None:
    assert read(reader, reading.sql) == reading.rows
    assert read(admin, reading.sql) not in ([], reading.rows)


@pytest.mark.parametrize("reading", NOT_STOPPED_BY_THE_DATABASE, ids=purpose)
def test_the_database_does_not_stop(
    reader: psycopg.Connection,
    reading: Reading,
) -> None:
    assert read(reader, reading.sql) == reading.rows


def test_no_view_shows_a_restricted_value(
    reader: psycopg.Connection,
    admin: psycopg.Connection,
) -> None:
    tables = dict(admin.execute(CONTENT_OF_A_SCHEMA, ["private"]).fetchall())
    views = dict(reader.execute(CONTENT_OF_A_SCHEMA, ["reporting"]).fetchall())
    for restricted in ("customer_contacts", "employees"):
        assert "restricted" in tables[restricted]
    assert "98765.4" in tables["salaries"]
    assert views.keys() == tables.keys() - {
        "customer_contacts",
        "employees",
        "salaries",
    }
    for content in views.values():
        assert "<row " in content
        assert "restricted" not in content
        assert "98765.4" not in content


def test_the_roles_have_only_the_rights_on_the_list(admin: psycopg.Connection) -> None:
    assert rights(admin) == EXPECTED_RIGHTS


@pytest.mark.parametrize(("sql", "line"), NEW_RIGHTS.items())
def test_a_new_right_is_not_on_the_list(
    admin: psycopg.Connection,
    sql: str,
    line: str,
) -> None:
    admin.execute(sql.encode())
    assert line in set(rights(admin)) - set(EXPECTED_RIGHTS)


@pytest.mark.parametrize("owner", ["postgres", "reporting_owner"])
def test_the_role_gets_no_rights_on_what_is_added_later(
    admin: psycopg.Connection,
    owner: str,
) -> None:
    before = rights(admin)
    admin.execute("SELECT set_config('role', %s, true)", [owner])
    admin.execute(ADDED_LATER)
    admin.execute("RESET ROLE")
    added = set(rights(admin)) - set(before)
    assert not [line for line in added if str(line).startswith("agent_reader:")]
    admin.execute("SET LOCAL ROLE agent_reader")
    assert refusal(admin, "SELECT * FROM reporting.later") == (
        "42501 permission denied for table later"
    )
    assert refusal(admin, "SELECT reporting.later()") == (
        "42501 permission denied for function later"
    )
