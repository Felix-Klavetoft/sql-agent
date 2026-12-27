import pytest
lazy import psycopg

from sql_agent.query_check import check_query
from tests.test_query_check import ACCEPTED, Accepted, purpose


@pytest.mark.parametrize("case", ACCEPTED, ids=purpose)
def test_an_accepted_query_runs_in_postgresql(
    reader: psycopg.Connection,
    case: Accepted,
) -> None:
    reader.execute(check_query(case.sql).encode()).fetchall()
