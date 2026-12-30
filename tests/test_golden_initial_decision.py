"""Golden prompt test: initial decision point."""

from tests.golden_helpers import (
    DECK_GOBLINS,
    DECK_RED_STOMPY,
)
from tests.golden_test_identities import golden_test


@golden_test("initial_decision")
def test_initial_decision(play_golden):
    """Verify the prompt at the very first LLM decision point.

    Script: pass_priority (to get the initial decision) then get_game_state.
    The golden file captures the full messages array the LLM would receive
    at this point — system prompt, initial user message, and two tool results.
    """
    play_golden(
        deck_a=DECK_RED_STOMPY,
        deck_b=DECK_GOBLINS,
        script_a=[
            # Choose TestPlayer as starting player, keep hand.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"index": 0}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"answer": False}},
            # First real decision point — capture state.
            {"name": "pass_priority", "arguments": {}},
            {"name": "get_game_state", "arguments": {}},
        ],
    )
