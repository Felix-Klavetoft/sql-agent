import pytest

from trials.query_rules import CASES, Case, rejection


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.purpose)
def test_query_is_accepted_or_rejected_for_the_expected_reason(case: Case) -> None:
    assert rejection(case.sql) == case.rejection
