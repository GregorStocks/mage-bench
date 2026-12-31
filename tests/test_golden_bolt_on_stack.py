"""Golden prompt test: two Lightning Bolts on the stack."""

from magebench.game.game_export_types import BuiltGameExport, StackTarget
from tests.golden_helpers import DECK_BOLT_AND_BURN, DECK_FILLER
from tests.golden_test_identities import golden_test


def _check_bolts(game: BuiltGameExport) -> None:
    pilot, opponent = game.players
    assert pilot.tool_calls_failed == opponent.tool_calls_failed == 0
    (state,) = [event for event in game.llm_events if event.type == "tool_call" and event.tool == "get_game_state"]
    snapshot = next(s for s in game.snapshots if s.seq == state.game_seq)
    assert snapshot.active_player == snapshot.priority_player == pilot.name
    assert snapshot.phase == "POSTCOMBAT_MAIN"
    board = next(player.battlefield for player in snapshot.players if player.name == pilot.name)
    (memnite,) = [card for card in board if card.name == "Memnite"]
    assert memnite.id == "p13"

    top, bottom = snapshot.stack
    assert top.name == bottom.name == "Lightning Bolt"
    assert top.targets == [StackTarget(name="Memnite", id=memnite.id)]
    assert bottom.targets == [StackTarget(name=opponent.name, id="p1")]


@golden_test("bolt_on_stack")
def test_bolt_on_stack(play_golden):
    """Put a Bolt targeting Memnite above one targeting the opponent."""
    play_golden(
        deck_a=DECK_BOLT_AND_BURN,
        deck_b=DECK_FILLER,
        check_export=_check_bolts,
        script_a=[
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # T1: Play Mountain and immediately select Memnite. Its single
            # cast ability needs confirmation before we can yield the turn.
            {"name": "choose_action", "arguments": {"choice": "p14"}},
            {"name": "choose_action", "arguments": {"choice": "p13"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {"until": "end_of_turn"}},
            {"name": "pass_priority", "arguments": {"until": "my_turn"}},
            # T2: Play Badlands and leave Memnite out of combat.
            {"name": "choose_action", "arguments": {"choice": "p10"}},
            {"name": "pass_priority", "arguments": {"until": "declare_attackers"}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            {"name": "pass_priority", "arguments": {"until": "postcombat_main"}},
            # Keep priority between casts. Memnite changes the target indexes.
            {"name": "choose_action", "arguments": {"choice": "p11"}, "golden_blunder": True},
            {"name": "choose_action", "arguments": {"choice": "p1"}},
            {"name": "choose_action", "arguments": {"choice": "p12"}},
            {"name": "choose_action", "arguments": {"choice": "p13"}},
            {"name": "get_game_state", "arguments": {}},
        ],
    )
