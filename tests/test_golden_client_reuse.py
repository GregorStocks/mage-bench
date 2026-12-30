"""Exercise cancellation and reuse against a live server on the same connections."""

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
    """Cancel a reservation, a table with unresponsive players, and two games by concession."""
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
    completed_logs = {}
    for case in ("owner", "one", "two"):
        with monkeypatch.context() as patch:
            if case == "owner":
                # Neither seat can concede. The table owner has to wake the blocked
                # choice and finish the game without awarding either player a win.
                patch.setattr(golden.GoldenSeat, "concede", lambda _seat: None)
            with pytest.raises(CancelledGameError) as cancelled:
                run(case)
            assert not getattr(cancelled.value, "__notes__", ())
        if case == "owner":
            server_log = tmp_path / case / "server_game_events.jsonl"
            end = json.loads(server_log.read_text().splitlines()[-1])
            assert end["type"] == "game_end"
            assert end["winner"] is None
            assert end["cancelled"] is True
        for path, content in completed_logs.items():
            assert path.read_bytes() == content, f"Late write to {path} after cancellation"
        for name in ("game_events.jsonl", "server_game_events.jsonl"):
            path = tmp_path / case / name
            completed_logs[path] = path.read_bytes()
