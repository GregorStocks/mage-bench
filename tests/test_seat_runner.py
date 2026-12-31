"""Seat supervision, process isolation and the external player configuration."""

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

from magebench.game.competitors import Harness
from magebench.orchestration import docker_seat
from magebench.orchestration.config import Config, ExternalPlayer, InferenceRoute, PilotPlayer
from magebench.orchestration.game_processes import PythonRunner, RunningPlayer, start_player
from magebench.orchestration.game_service import Seat, SeatStatus
from tests.fixtures.seat_client import IMAGE

SEAT = Seat("Alpha", "worker", "private-endpoint")
PLAYER = ExternalPlayer(
    "Alpha",
    ["test-cli", "argument with spaces"],
    "Win the game",
    ["pass_priority"],
    10,
    IMAGE,
    None,
    Harness(name="test-cli", version="1"),
)


@pytest.mark.parametrize("route", [None, {"provider": "openrouter", "model": "test/model"}])
def test_external_config_only_sends_match_fields_and_permissions_to_java(tmp_path, project_root, route):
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
                        "image": PLAYER.image,
                        "inference": route,
                        "harness": {"name": "test-cli", "version": "1"},
                        "tools": PLAYER.tools,
                        "decisionTimeoutSeconds": 10,
                    },
                    {"type": "cpu", "name": "Bravo", "ai": "COMPUTER_MAD", "deck": deck},
                ],
            }
        )
    )
    config = Config(config_file=path)
    config.load_config()
    assert config.agents == [replace(PLAYER, deck=deck, inference=InferenceRoute.parse(route))]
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
        {"image": "python:latest"},
        {"image": "--privileged"},
        {"image": "host/path@sha256:invalid"},
        {"image": "sha256:" + "a" * 63},
        {"image": "sha256:" + "z" * 64},
        {"inference": {"provider": "openrouter"}},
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


@pytest.mark.parametrize("volume", [False, True])
def test_remove_the_created_container_if_start_fails(tmp_path, monkeypatch, volume):
    seat = replace(SEAT, endpoint="http://127.0.0.1:6789/mcp/host-only")
    docker = Mock(side_effect=["ours", '[{"Type":"volume"}]' if volume else "[]", "ours"])
    attach = Mock(side_effect=OSError("attach failed"))
    monkeypatch.setattr(docker_seat, "_docker", docker)
    monkeypatch.setattr(subprocess, "Popen", attach)
    error, message = (ValueError, "volumes") if volume else (OSError, "attach failed")
    with pytest.raises(error, match=message), start_player(PLAYER, seat, tmp_path, tmp_path):
        pytest.fail("started")
    create, inspect, remove = [call.args for call in docker.call_args_list]
    env, *args = create
    assert set(env) == {"HOME", "PATH", "DOCKER_CONFIG"}
    assert not Path(env["HOME"]).exists()
    assert args[0] == "create" and args[-2:] == PLAYER.command
    assert seat.endpoint not in str(create)
    assert inspect[-1] == "ours"
    assert attach.call_count == (0 if volume else 1)
    assert remove == (env, "rm", "--force", "--volumes", "ours")


def test_terminal_log_is_private_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(docker_seat, "_MAX_OUTPUT", 8)
    source = tmp_path / "stdout"
    source.write_bytes(b"too many bytes")
    log = tmp_path / "player.log"
    with pytest.raises(ValueError, match="terminal log limit"):
        docker_seat._save_output(source.open("rb"), log)
    assert log.stat().st_mode & 0o077 == 0
    assert not log.read_bytes()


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


def test_builtin_process_group_cleanup(tmp_path, monkeypatch):
    code = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
print(child.pid, flush=True)
"""
    prepare = PythonRunner.prepare

    def script(runner, assignment):
        return replace(prepare(runner, assignment), argv=[sys.executable, "-c", code])

    monkeypatch.setattr(PythonRunner, "prepare", script)
    player = PilotPlayer("Alpha", deck="test", model="offline", system_prompt="Win")
    with start_player(player, SEAT, tmp_path, tmp_path) as runner:
        assert runner.process.wait(timeout=10) == 0
        child = psutil.Process(int((tmp_path / "Alpha_pilot.log").read_text()))
        assert os.getpgid(child.pid) == runner.process.pid
        assert SEAT.endpoint not in repr(runner)
        # An eliminated CLI exited first. Reap its helpers while the table remains active.
        monkeypatch.setattr(Seat, "status", lambda _seat: SeatStatus("finished"))
        runner.check()
        child.wait(timeout=5)
        monkeypatch.setattr(os, "killpg", Mock(side_effect=AssertionError("signalled a closed group")))


def test_wrong_seat_fails_before_launch(tmp_path):
    with (
        pytest.raises(ValueError, match="cannot use seat"),
        start_player(PLAYER, replace(SEAT, name="Bravo"), tmp_path, tmp_path),
    ):
        pytest.fail("started")
    assert not list(tmp_path.iterdir())
