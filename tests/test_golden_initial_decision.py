"""Golden prompt test: the first turn-one decision after keeping a hand."""

from magebench.game.game_export_types import BuiltGameExport
from tests.golden_helpers import (
    DECK_GOBLINS,
    DECK_RED_STOMPY,
)
from tests.golden_test_identities import golden_test


def _check_first_decision(game: BuiltGameExport) -> None:
    assert all(player.tool_calls_failed == 0 for player in game.players)
    first_main = next(snapshot for snapshot in game.snapshots if snapshot.phase == "PRECOMBAT_MAIN")
    assert first_main.turn == 1
    assert first_main.active_player == first_main.priority_player == game.players[0].name
    (state,) = [event for event in game.llm_events if event.type == "tool_call" and event.tool == "get_game_state"]
    assert state.game_seq == first_main.seq


@golden_test("initial_decision")
def test_initial_decision(play_golden):
    """Capture the playable opening hand before passing priority for the first time."""
    play_golden(
        deck_a=DECK_RED_STOMPY,
        deck_b=DECK_GOBLINS,
        check_export=_check_first_decision,
        script_a=[
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "assert_action", "arguments": {"action_type": "GAME_ASK", "message_contains": "Mulligan"}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # Keeping returns the first decision. Passing again would skip it.
            {
                "name": "assert_action",
                "arguments": {
                    "action_type": "GAME_SELECT",
                    "response_type": "select",
                    "message_contains": "Play spells and abilities",
                },
            },
            {"name": "get_game_state", "arguments": {}},
        ],
    )
