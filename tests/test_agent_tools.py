import sys

import pytest

from trials.agent_tools import ALL_EFFECTS, FAKE_KEY, LIMITS, OUR_TOOLS, run_agent

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the decoys use shell commands for macOS and Linux",
)


def test_limited_agent_has_only_our_three_tools_beside_unwanted_ones() -> None:
    outcome = run_agent()

    assert outcome.reported_tools == OUR_TOOLS
    assert outcome.offered_tools == OUR_TOOLS
    assert outcome.answered_tools == OUR_TOOLS
    assert outcome.effects == frozenset()


def test_limited_agent_calls_only_the_fake_model_with_the_fake_key() -> None:
    outcome = run_agent()

    assert outcome.other_requests == ()
    assert outcome.credentials == {FAKE_KEY}


def test_only_an_agent_without_the_limit_saves_the_conversation() -> None:
    assert run_agent().saved_conversations == 0
    assert run_agent(["extra_args"]).saved_conversations == 1


def test_every_decoy_has_an_effect_on_an_agent_without_limits() -> None:
    assert run_agent(LIMITS).effects == ALL_EFFECTS
