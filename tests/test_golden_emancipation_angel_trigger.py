"""Golden prompt test: Emancipation Angel ETB target prompt."""

from tests.golden_helpers import (
    DECK_EMANCIPATION_ANGEL,
    DECK_FILLER,
    assert_observer_log,
)
from tests.golden_test_identities import golden_test


@golden_test("emancipation_angel_trigger")
def test_emancipation_angel_trigger(play_golden):
    """Capture the prompt when Emancipation Angel's ETB trigger asks for a target."""
    result = play_golden(
        deck_a=DECK_EMANCIPATION_ANGEL,
        deck_b=DECK_FILLER,
        script_a=[
            # Choose TestPlayer as starting player, keep hand.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "no"}},
            # Opponent's opening hand is Mountain p3-p9.
            # TestPlayer's opening hand alphabetical: Black Lotus=p10,
            # Emancipation Angel=p11, Plains=p12-p16.
            # T1: Play Plains.
            {"name": "pass_priority", "arguments": {}},
            {"name": "choose_action", "arguments": {"choice": "p12"}},
            # Cast Black Lotus.
            {"name": "choose_action", "arguments": {"choice": "p10"}},
            {"name": "choose_action", "arguments": {"choice": "0"}},
            {"name": "pass_priority", "arguments": {}},
            # Cast Emancipation Angel, then pass so it resolves and the
            # script stops on the trigger's target-selection prompt.
            {"name": "choose_action", "arguments": {"choice": "p11"}},
            {"name": "pass_priority", "arguments": {}},
        ],
    )

    # Conceding at the choice must leave the resolving trigger on the published stack.
    events = assert_observer_log(result.game_dir)
    final = next(event for event in reversed(events) if event["type"] == "state_snapshot")
    assert [ability["source_card"] for ability in final["stack"]] == ["Emancipation Angel"]
