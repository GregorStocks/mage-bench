"""Golden prompt test: Dark Depths combo with Marit Lage lethal attack."""

import json

from tests.golden_helpers import (
    DECK_DARK_DEPTHS_COMBO,
    DECK_FILLER,
    assert_observer_log,
)
from tests.golden_test_identities import golden_test


@golden_test("dark_depths_combo")
def test_dark_depths_combo(play_golden):
    """Dark Depths + Thespian's Stage combo into Marit Lage lethal attack.

    Opponent's 7 Mountains = p3-p9. TestPlayer's hand (alphabetical):
    Black Lotus=p10, Dark Depths=p11, Plains=p12..p15, Thespian's Stage=p16.

    Script: choose starting player, keep hand, play Dark Depths T1,
    play Thespian's Stage + Black Lotus T2, activate Stage copying
    Dark Depths (legend rule + state trigger creates Marit Lage),
    then attack on the next turn.
    """
    result = play_golden(
        deck_a=DECK_DARK_DEPTHS_COMBO,
        deck_b=DECK_FILLER,
        script_a=[
            # Choose TestPlayer as starting player, keep hand.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # Turn 1: Play Dark Depths (p11, enters with 10 ice counters).
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p11"}},
            # Turn 2: Play Thespian's Stage (p16), then Black Lotus (p10)
            # so the combo does not need extra land-drop turns.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p16"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p10"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            # Activate Thespian's Stage. Auto-tap spends Black Lotus for {2}.
            {"name": "pass_priority", "arguments": {}},
            {
                "name": "choose_action",
                "arguments": {"choice": "p16"},
                "golden_blunder": True,
            },
            # GAME_CHOOSE_ABILITY: index 1 = "{2}, {T}: copy target land."
            # (index 0 is the mana ability "{T}: Add {C}.")
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "1"}},
            # Target the original Dark Depths (p11) for the copy.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p11"}},
            # Legend rule: "Select a Dark Depths to keep" — keep the copy
            # (index 1 = p9, 0 ice counters). State trigger then creates
            # Marit Lage (20/20 flying indestructible).
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "1"}},
            # Jump straight to the next attack step instead of spending a turn
            # on extra Plains plays.
            {"name": "pass_priority", "arguments": {"until": "my_turn"}},
            {"name": "pass_priority", "arguments": {"until": "declare_attackers"}},
            {
                "name": "choose_action",
                "arguments": {"attackers": "all"},
                "golden_blunder": True,
            },
            # Capture state with Marit Lage attacking before combat damage.
            {"name": "get_game_state", "arguments": {}},
            # Pass priority — combat damage resolves, Opponent dies (game_over).
            {"name": "pass_priority", "arguments": {}},
        ],
    )

    # Compare the pilot's actual terminal response to the view published by its
    # bridge at release, even when END_GAME_INFO beats GAME_OVER to the client.
    final = json.loads((result.game_dir / "seat-0-final.json").read_text())
    final_state = final["state"]
    history = final["history"]
    pilot_log = result.game_dir / f"{result.game.seats[0].name}_llm.jsonl"
    calls = [json.loads(line) for line in pilot_log.read_text().splitlines()]
    last = next(event for event in reversed(calls) if event["type"] == "tool_call")
    assert last["tool"] == "pass_priority"
    terminal = json.loads(last["result"])
    assert history["history"].count("lost 20 life") == 1
    assert terminal["game_over"] is True
    assert "player_dead" not in terminal
    events = assert_observer_log(result.game_dir)
    assert terminal["game_seq"] == final_state["game_seq"] == events[-1]["game_seq"]

    # The loss announcement may reach the opponent before the final callback.
    loss = result.autopass_terminal
    assert loss is not None
    assert loss["stop_reason"] == "game_over"
    assert loss["game_over"] is True
    assert loss["player_dead"] is True
    opponent = json.loads((result.game_dir / "seat-1-final.json").read_text())
    assert loss["game_seq"] == opponent["state"]["game_seq"] == events[-1]["game_seq"]
