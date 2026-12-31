"""Golden prompt test: Mana Drain into Fact or Fiction."""

from magebench.game.game_export_types import BuiltGameExport
from tests.golden_helpers import DECK_BLACK_LOTUS_DIVINATION, DECK_MANA_DRAIN_FOF
from tests.golden_test_identities import golden_test


def _check_mana_drain(game: BuiltGameExport) -> None:
    pilot, opponent = game.players
    assert pilot.tool_calls_failed == opponent.tool_calls_failed == 0
    (counter,) = [a for a in game.actions if a.message == "Divination is countered by Mana Drain"]
    opponent_main = next(s for s in game.snapshots if s.active_player == opponent.name and s.phase == "PRECOMBAT_MAIN")
    assert opponent_main.seq < counter.seq

    # Inspect the decisions on either side of the cast. The only other
    # mana source is the Island, which must pay the blue pip.
    assert game.decisions is not None
    cast_args = {"choice": "p11", "mana_plan": "COLORLESS"}
    (decision,) = [d for d in game.decisions if d.chosen_args == cast_args]
    assert decision.player == pilot.name
    before = game.snapshots[decision.snapshot_index]
    assert counter.seq < before.seq == decision.action_seq
    assert before.turn == opponent_main.turn + 1
    assert before.phase == "PRECOMBAT_MAIN"
    assert before.active_player == before.priority_player == pilot.name
    ready = next(player for player in before.players if player.name == pilot.name)
    assert ready.mana_pool == {"C": 3}
    (island,) = ready.battlefield
    assert island.name == "Island" and island.tapped is False

    assert decision.action_result is not None
    assert decision.action_result["mana_plan_set"] is True
    after = next(s for s in game.snapshots if s.seq == decision.action_result["game_seq"])
    assert after.seq > before.seq and after.turn == before.turn
    (spell,) = after.stack
    assert spell.name == "Fact or Fiction"
    paid = next(player for player in after.players if player.name == pilot.name)
    assert paid.mana_pool is None
    (tapped,) = paid.battlefield
    assert tapped.id == island.id and tapped.tapped is True

    (pile,) = [d for d in game.decisions if d.action_type == "GAME_CHOOSE_PILE"]
    assert pile.player == pilot.name and pile.chosen_args == {"pile": 1}


@golden_test("mana_drain_fact_or_fiction")
def test_mana_drain_into_fact_or_fiction(play_golden):
    """Counter Divination, spend the three colorless mana and take the three-card pile."""
    play_golden(
        deck_a=DECK_MANA_DRAIN_FOF,
        deck_b=DECK_BLACK_LOTUS_DIVINATION,
        check_export=_check_mana_drain,
        script_a=[
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # T1: Play Island, cast Black Lotus and confirm its spell ability.
            {"name": "choose_action", "arguments": {"choice": "p12"}},
            {"name": "choose_action", "arguments": {"choice": "p10"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            # Let the opponent's Lotus resolve, then respond to Divination.
            {"name": "pass_priority", "arguments": {"until": "end_of_turn"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p16"}},
            # T2: The delayed trigger resolves before the first playable decision.
            {"name": "pass_priority", "arguments": {"until": "my_turn"}},
            {"name": "choose_action", "arguments": {"choice": "p11", "mana_plan": "COLORLESS"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"pile": 1}},
            {"name": "get_game_state", "arguments": {}},
        ],
        script_b=[
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # T1: Confirm Black Lotus, let it resolve and cast Divination.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p3"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p4"}},
            # Pass through Mana Drain and its delayed trigger, then split 3/2.
            {"name": "pass_priority", "arguments": {"until": "end_of_turn"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
        ],
    )
