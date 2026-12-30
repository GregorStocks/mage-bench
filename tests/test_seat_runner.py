"""Seat supervision, process isolation and the trusted external player configuration."""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import psutil
import pytest

from magebench.orchestration.config import Config, ExternalPlayer, PilotPlayer
from magebench.orchestration.game_processes import RunningPlayer, start_player
from magebench.orchestration.game_service import Seat, SeatStatus

SEAT = Seat("Alpha", "worker", "private-endpoint")
PLAYER = ExternalPlayer("Alpha", ["test-cli", "argument with spaces"], "Win the game", ["pass_priority"], 10)


def test_external_config_only_sends_match_fields_and_permissions_to_java(tmp_path, project_root):
    path = tmp_path / "game.json"
    deck = "tests/decks/filler_opponent.dck"
    path.write_text(
        json.dumps(
            {
                "gameType": "Two Player Duel",
                "deckType": "Constructed - Legacy",
                "matchTimeLimit": "NONE",
                "matchBufferTime": "NONE",
                "customStartLife": 0,
                "players": [
                    {
                        "type": "external",
                        "name": "Alpha",
                        "deck": deck,
                        "command": PLAYER.command,
                        "objective": PLAYER.objective,
                        "tools": PLAYER.tools,
                        "decisionTimeoutSeconds": 10,
                    },
                    {"type": "cpu", "name": "Bravo", "deck": deck},
                ],
            }
        )
    )
    config = Config(config_file=path)
    config.load_config()
    assert config.agents == [replace(PLAYER, deck=deck)]
    assert config.game_request(project_root, tmp_path)["players"][0] == {
        "name": "Alpha",
        "type": "agent",
        "tools": PLAYER.tools,
        "deck": str(project_root / deck),
    }


@pytest.mark.parametrize("tools", [["pass_priority"], ["get_game_state"]])
def test_pilot_requires_tools_for_prefetch_and_context_refresh(tmp_path, project_root, tools):
    config = Config(
        game_type="Two Player Duel",
        deck_type="Constructed - Legacy",
        match_time_limit="NONE",
        match_buffer_time="NONE",
        custom_start_life=0,
        pilot_players=[PilotPlayer("Alpha", deck="tests/decks/filler_opponent.dck", tools=tools)],
    )
    with pytest.raises(ValueError, match="requires pass_priority and get_game_state"):
        config.game_request(project_root, tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"command": "shell"},
        {"command": []},
        {"command": [""]},
        {"tools": []},
        {"tools": ["pass_priority"] * 2},
        {"tools": [None]},
        {"objective": " "},
        {"decision_timeout_seconds": 0},
        {"decision_timeout_seconds": True},
    ],
)
def test_reject_malformed_player_before_launch(changes):
    with pytest.raises(ValueError, match="External player Alpha"):
        replace(PLAYER, **changes)


def test_supervisor_charges_only_one_pending_decision_at_a_time(monkeypatch):
    process = Mock()
    process.poll.return_value = None
    runner = RunningPlayer(SEAT, process, 10, since=0)
    clock = Mock(return_value=60)
    monkeypatch.setattr(time, "monotonic", clock)
    status = Mock(return_value=SeatStatus("initializing"))
    monkeypatch.setattr(Seat, "status", status)
    with pytest.raises(TimeoutError, match="initialize MCP"):
        runner.check()
    status.return_value = SeatStatus("waiting")
    runner.check()
    clock.return_value = 1000
    runner.check()
    status.return_value = SeatStatus("deciding", 1)
    runner.check()
    clock.return_value = 1009
    status.return_value = SeatStatus("deciding", 2)
    runner.check()
    clock.return_value = 1010
    runner.check()
    clock.return_value = 1019
    with pytest.raises(TimeoutError, match="stalled on decision 2"):
        runner.check()


def test_exit_status_and_final_trace_deadline(monkeypatch):
    process = Mock()
    monkeypatch.setattr(os, "killpg", Mock())
    monkeypatch.setattr(Seat, "status", lambda _seat: SeatStatus("waiting"))
    process.poll.return_value = 0
    with pytest.raises(RuntimeError, match="exited before seat completion"):
        RunningPlayer(SEAT, process, 10).check()
    process.poll.return_value = 9
    with pytest.raises(RuntimeError, match="exited with code 9"):
        RunningPlayer(SEAT, process, 10).check()
    process.wait.side_effect = subprocess.TimeoutExpired("player", 1)
    with pytest.raises(TimeoutError, match="did not exit"):
        RunningPlayer(SEAT, process, 10).drain(0)


def test_private_workspace_and_process_group_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "private-key")
    monkeypatch.setenv("OTHER_SEAT", "other-url")
    code = """
import json, os, subprocess, sys
assert "OPENROUTER_API_KEY" not in os.environ and "OTHER_SEAT" not in os.environ
assert os.path.samefile(os.getcwd(), os.environ["HOME"])
assert os.environ["MAGEBENCH_SEAT_ENDPOINT"] == "private-endpoint"
child = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
print(json.dumps([os.getcwd(),child.pid]),flush=True)
"""
    with start_player(replace(PLAYER, command=[sys.executable, "-c", code]), SEAT, tmp_path, tmp_path) as runner:
        assert runner.process.wait(timeout=10) == 0
        home, pid = json.loads((tmp_path / "Alpha_external.log").read_text())
        assert Path(home).is_dir()
        child = psutil.Process(pid)
        assert os.getpgid(pid) == runner.process.pid
        assert SEAT.endpoint not in repr(runner)
        # An eliminated CLI exited first. Reap its helpers while the table remains active.
        monkeypatch.setattr(Seat, "status", lambda _seat: SeatStatus("finished"))
        runner.check()
        child.wait(timeout=5)
        monkeypatch.setattr(os, "killpg", Mock(side_effect=AssertionError("signalled a closed group")))
    assert not Path(home).exists()


def test_wrong_seat_fails_before_launch(tmp_path):
    with (
        pytest.raises(ValueError, match="cannot use seat"),
        start_player(PLAYER, replace(SEAT, name="Bravo"), tmp_path, tmp_path),
    ):
        pytest.fail("started")
    assert not list(tmp_path.iterdir())
