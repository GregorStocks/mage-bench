"""Golden prompt test: pass_priority until=end_of_turn skips playable cards."""

from tests.golden_helpers import (
    DECK_BOLT_AND_BURN,
    DECK_FILLER,
)
from tests.golden_test_identities import golden_test


@golden_test("end_of_turn_yield")
def test_end_of_turn_yield(play_golden):
    """pass_priority(until=end_of_turn) skips main phase with playable cards.

    Script: T1 play Mountain, then pass_priority(until="end_of_turn").
    Lightning Bolt and Memnite are playable but end_of_turn should skip
    past them, advancing to the END_TURN step before returning.
    """
    play_golden(
        deck_a=DECK_BOLT_AND_BURN,
        deck_b=DECK_FILLER,
        script_a=[
            # Choose TestPlayer as starting player, keep hand.
            # Opponent's 7 Mountains = p3-p9; TestPlayer's hand alphabetical:
            # Badlands=p10, LB=p11, LB=p12, Memnite=p13, Mountain=p14,
            # Plateau=p15, Taiga=p16.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # T1: Play Mountain — Lightning Bolt and Memnite become playable.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p14"}},
            # Skip to end of turn — should auto-pass through main phase
            # despite Lightning Bolt and Memnite being playable.
            {"name": "pass_priority", "arguments": {"until": "end_of_turn"}},
            # Capture game state — should be at END_TURN step with
            # Lightning Bolt still in hand (not auto-cast).
            {"name": "get_game_state", "arguments": {}},
        ],
    )
