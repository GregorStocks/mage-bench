"""Golden test: Ancient Stirrings triggers lookedAt zone short ID conflict."""

import json

from tests.golden_helpers import (
    DECK_ANCIENT_STIRRINGS,
    DECK_FILLER,
    assert_observer_log,
)
from tests.golden_test_identities import golden_test


@golden_test("ancient_stirrings_short_id")
def test_ancient_stirrings_short_id_conflict(play_golden, tmp_path):
    """Cast Ancient Stirrings, select a card from lookedAt zone, verify no ID conflicts.

    Reproduces bug where cards in lookedAt get local short IDs (findCardViewById
    doesn't search lookedAt), then register() throws when the card appears in
    hand with a different server-assigned ID.

    Stop at the ordering prompt so concession interrupts resolution. Neither
    the unchosen cards nor the spell should move after the game ends.
    """
    result = play_golden(
        # The export ID comes from the game directory and predates the more specific case ID.
        game_dir=tmp_path / "ancient_stirrings",
        deck_a=DECK_ANCIENT_STIRRINGS,
        deck_b=DECK_FILLER,
        script_a=[
            # Choose TestPlayer as starting player, keep hand.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # T1: Play Forest (TestPlayer's hand alphabetical:
            # Ancient Stirrings=p10, Forest=p11, Plains=p12-p16).
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p11"}},
            # Cast Ancient Stirrings (chain after land play).
            {"name": "choose_action", "arguments": {"choice": "p10"}},
            # Pass priority — Ancient Stirrings resolves.
            # GAME_ASK: "Reveal a colorless card and put it into your hand?"
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "yes"}},
            # GAME_TARGET: Select which colorless card from the top 5.
            # This is where cards in lookedAt zone get local IDs (the bug trigger).
            {"name": "choose_action", "arguments": {"choice": "0"}},
            # Get game state — the selected card moved from lookedAt to hand.
            # Before fix: triggers "UUID already mapped to different short ID" error.
            {"name": "get_game_state", "arguments": {}},
        ],
    )

    calls = [json.loads(line) for line in (result.game_dir / "seat-0-mcp.jsonl").read_text().splitlines()]
    reveal, select, state, concede = calls[-4:]
    chosen = reveal["result"]["choices"][0]
    assert chosen["name"] == "Ornithopter"
    assert "ORDER to put on the BOTTOM" in select["result"]["message"]
    assert state["tool"] == "get_game_state"
    assert state["game_seq"] == select["game_seq"]
    pilot = result.game.seats[0].name
    hand = next(p["hand"] for p in state["result"]["players"] if p["name"] == pilot)
    assert any(card["id"] == chosen["id"] and card["name"] == chosen["name"] for card in hand)

    events = assert_observer_log(result.game_dir)
    assert concede["tool"] == "concede"
    assert concede["game_seq"] == events[-1]["game_seq"]
    final = next(event for event in reversed(events) if event["type"] == "state_snapshot")
    player = next(p for p in final["players"] if p["name"] == pilot)
    assert player["library_count"] == 0
    assert player["graveyard"] == []
    assert [spell["name"] for spell in final["stack"]] == ["Ancient Stirrings"]

    # Assert no short ID conflict errors in any tool result.
    for msg in result.prompt:
        if msg.get("role") == "tool":
            content = msg.get("content", "")
            assert "UUID already mapped to different short ID" not in content, (
                f"Short ID conflict in tool result: {content[:300]}"
            )
            assert "Short ID already mapped to different UUID" not in content, (
                f"Short ID conflict in tool result: {content[:300]}"
            )
