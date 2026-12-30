"""Run real seat subprocesses with only the pilot's provider replaced."""

import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from magebench.orchestration import batch_coordination
from magebench.orchestration.config import Config, ExternalPlayer, PilotPlayer, ReplayPlayer, SleepwalkerPlayer
from magebench.orchestration.game_processes import PythonRunner, RunningPlayer
from tests.golden_helpers import DECK_BOLT_AND_BURN, DECK_FILLER, REPO_ROOT
from tests.golden_test_identities import get_golden_test_identity, golden_test

CLIENT = Path(__file__).parent / "fixtures" / "seat_client.py"
TOOLS = ["pass_priority", "choose_action", "get_action_choices", "get_game_state"]


def _pilot(name, deck):
    return PilotPlayer(name, deck=deck, model="test/script", system_prompt=f"Win as {name}", tools=TOOLS)


def _external(name, mode, deck):
    return ExternalPlayer(
        name, [sys.executable, str(CLIENT), mode], f"Win as {name}", TOOLS, 1 if mode == "stall" else 20, deck
    )


@pytest.fixture
def duel(game_service, tmp_path, monkeypatch, request):
    identity = get_golden_test_identity(request.node.obj)
    a, b = identity.player_a_name, identity.player_b_name
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline")
    prepare = PythonRunner.prepare

    def offline(runner, assignment):
        command = prepare(runner, assignment)
        if runner.module != "pilot":
            return command
        return replace(command, argv=[sys.executable, "-m", "tests.fixtures.offline_pilot", *command.argv[3:]])

    monkeypatch.setattr(PythonRunner, "prepare", offline)

    stop = threading.Event()

    def play(mode, **lineup):
        config_file = tmp_path / f"{mode}.json"
        config_file.write_text("{}")
        config = Config(
            config_file=config_file,
            game_type="Two Player Duel",
            deck_type="Constructed - Legacy",
            match_time_limit="NONE",
            match_buffer_time="NONE",
            custom_start_life=3,
            skip_init_shuffling=True,
            **lineup,
        )
        session = batch_coordination.GameSession(0, tmp_path / mode, config)
        game = config.game_request(REPO_ROOT, session.game_dir)
        game.update(choosingPlayer=a, timeoutSeconds=45)
        monkeypatch.setattr(config, "game_request", lambda *_: game)
        batch_coordination._play_game(session, game_service, REPO_ROOT, stop)
        return session

    return a, b, play, stop


def _rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@golden_test("seat_runtime_mixed")
def test_seat_runtime_mixed(duel):
    a, b, play, _ = duel
    opponent = _external(b, "pass", DECK_FILLER)
    mixed = play("pilot", pilot_players=[_pilot(a, DECK_BOLT_AND_BURN)], external_players=[opponent])
    assert mixed.completed and mixed.winner == a, mixed.failure
    replayed = play("bolt", external_players=[_external(a, "bolt", DECK_BOLT_AND_BURN), opponent])
    assert replayed.completed and replayed.winner == a, replayed.failure
    raw = _rows(mixed.game_dir / f"{a}_llm.jsonl")
    trace = _rows(mixed.game_dir / f"{a}_llm_trace.jsonl")
    direct = _rows(replayed.game_dir / f"{a}_external.log")[1:]
    assert raw[0]["system_prompt"] == f"Win as {a}"
    assert set(raw[0]["available_tools"]) == set(TOOLS)
    calls = [row for row in raw if row["type"] == "tool_call"]
    assert [(row["tool"], row["arguments"], json.loads(row["result"])) for row in calls] == [
        (row["tool"], row["arguments"], row["data"]) for row in direct
    ]
    # The terminal reply ends the pilot loop before another model request.
    assert [row["request"]["messages"][-1]["content"] for row in trace[1:]] == [row["text"] for row in direct[:-1]]
    assert _rows(mixed.game_dir / f"{b}_external.log")[-1]["data"]["player_dead"]


@golden_test("seat_runtime_cancel")
def test_seat_runtime_cancel(duel, game_service, monkeypatch):
    a, b, play, stop = duel
    cancel = type(game_service).cancel
    active = []

    def observe_cancellation(service, game):
        seat = next(s for s in game.seats if s.name == a)
        active.append(seat.status())
        cancel(service, game)
        assert all(s.status().phase == "finished" for s in game.seats)

    monkeypatch.setattr(type(game_service), "cancel", observe_cancellation)
    for mode, error in [("exit", "exited before seat completion"), ("stall", "stalled on decision")]:
        session = play(
            mode, pilot_players=[_pilot(b, DECK_FILLER)], external_players=[_external(a, mode, DECK_BOLT_AND_BURN)]
        )
        assert not session.completed and error in session.failure, session.failure
        assert game_service._request("GET", f"/games/{session.game_id}", 5)["status"] == "cancelled"
    # Stop a live decision as the operator would. Cancellation releases the
    # blocked pilot and the runner must reap both processes before returning.
    check = RunningPlayer.check
    processes = {}

    def interrupt(runner):
        processes[runner.seat.name] = runner.process
        check(runner)
        if runner.status.phase == "deciding":
            stop.set()

    monkeypatch.setattr(RunningPlayer, "check", interrupt)
    interrupted = play(
        "interrupt",
        pilot_players=[_pilot(b, DECK_FILLER)],
        external_players=[_external(a, "stall", DECK_BOLT_AND_BURN)],
    )
    assert "Run interrupted" in interrupted.failure
    assert set(processes) == {a, b}
    assert all(process.returncode is not None for process in processes.values())
    assert [status.phase for status in active] == ["deciding"] * 3


@golden_test("seat_runtime_replay")
def test_seat_runtime_replay_and_sleepwalker(duel, tmp_path):
    a, b, play, _ = duel
    script = tmp_path / "moves.json"
    script.write_text(json.dumps([{"name": "pass_priority", "arguments": {}}]))
    # The replay captures its prompt, then concedes to the sleepwalker.
    game = play(
        "replay",
        replay_players=[ReplayPlayer(a, deck=DECK_FILLER, script=str(script))],
        sleepwalker_players=[SleepwalkerPlayer(b, deck=DECK_FILLER)],
    )
    assert game.completed and game.winner == b, game.failure
    assert (game.game_dir / f"{a}_golden_prompt.json").is_file()
