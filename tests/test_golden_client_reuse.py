"""Exercise cancellation against a live server, twice on the same connections."""

import dataclasses
import json

import pytest

from tests import golden_helpers as golden
from tests.golden_test_identities import golden_test


class CancelledGameError(Exception):
    pass


@golden_test("client_reuse")
def test_client_reuse_after_cancellation(
    xmage_server, tmp_path, project_root, bridge_session, opponent_session, spectator_process, monkeypatch
):
    """Abandon a reserved table, then two live games at their first choice."""
    server, port = xmage_server

    def cancel_before_start(*_args):
        raise CancelledGameError

    def cancel_first_choice(bridge, _script, _game_dir, player_name, _deck):
        result = bridge.call_tool("pass_priority")
        decision = json.loads(result)
        assert decision["stop_reason"] == "non_priority_action"
        assert decision["game_seq"] == 1
        assert player_name in result
        raise CancelledGameError

    def run(case):
        golden.run_golden_scenario(
            server=server,
            port=port,
            project_root=project_root,
            game_dir=tmp_path / case,
            deck_a=golden.DECK_BOLT_AND_BURN,
            deck_b=golden.DECK_FILLER,
            script_a=[],
            golden_name=case,
            bridge_a=dataclasses.replace(bridge_session, player_name=f"{bridge_session.player_name}_{case}"),
            bridge_b=dataclasses.replace(opponent_session, player_name=f"{opponent_session.player_name}_{case}"),
            spectator=spectator_process,
        )

    with monkeypatch.context() as patch:
        patch.setattr(spectator_process, "start_match", cancel_before_start)
        with pytest.raises(CancelledGameError) as cancelled:
            run("pre")
        assert not getattr(cancelled.value, "__notes__", ())

    monkeypatch.setattr(golden, "_run_pilot_on_bridge", cancel_first_choice)
    for case in ("one", "two"):
        with pytest.raises(CancelledGameError) as cancelled:
            run(case)
        assert not getattr(cancelled.value, "__notes__", ())
