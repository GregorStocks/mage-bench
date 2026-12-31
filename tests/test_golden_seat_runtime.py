"""Run real seat subprocesses with only the pilot's provider replaced."""

import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest

from magebench.analysis.blunder.blunder_analysis import build_decision_prompt
from magebench.analysis.blunder.blunder_context import actions_by_turn, game_overview
from magebench.game.competitors import Harness
from magebench.game.export_game import build_export
from magebench.game.game_export_types import game_export_to_jsonable
from magebench.game.game_log import merge_game_log
from magebench.orchestration import batch_coordination
from magebench.orchestration.config import (
    Config,
    CpuPlayer,
    ExternalPlayer,
    InferenceRoute,
    PilotPlayer,
    ReplayPlayer,
    SleepwalkerPlayer,
)
from magebench.orchestration.game_processes import PythonRunner, RunningPlayer
from tests.fixtures.seat_client import IMAGE
from tests.golden_helpers import DECK_BOLT_AND_BURN, DECK_FILLER, REPO_ROOT, extract_blunder_decisions
from tests.golden_test_identities import get_golden_test_identity, golden_test

CLIENT = Path(__file__).parent / "fixtures" / "seat_client.py"
TOOLS = ["pass_priority", "choose_action", "get_action_choices", "get_game_state"]


def _pilot(name, deck):
    return PilotPlayer(name, deck=deck, model="test/script", system_prompt=f"Win as {name}", tools=TOOLS)


def _external(name, mode, deck):
    return ExternalPlayer(
        name=name,
        command=["python3", "-c", CLIENT.read_text(), mode],
        objective=f"Win as {name}",
        tools=TOOLS,
        decision_timeout_seconds=1 if mode == "stall" else 20,
        image=IMAGE,
        inference=None,
        harness=Harness(name="test-cli", version="1"),
        deck=deck,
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


def _export_duel(session, a, b):
    rows = _rows(session.game_dir / "seat-0-mcp.jsonl")
    opponent = _rows(session.game_dir / "seat-1-mcp.jsonl")
    for seat, (name, calls) in enumerate([(a, rows), (b, opponent)]):
        for seq, event in enumerate(calls, 1):
            assert (event["game_id"], event["seat"], event["player"]) == (session.game_id, seat, name)
            assert event["seq"] == seq
            assert event["call_id"] == f"{session.game_id}:{seat}:{seq}"
            assert event["text"]
            assert event["game_seq"] == event["result"]["game_seq"]
    assert rows[0]["tool"] == "pass_priority"
    assert rows[0]["result"]["choices"] == rows[1]["result"]["choices"]
    assert rows[4]["arguments"] == rows[5]["arguments"] == {"choice": "9"}
    assert rows[4]["result"]["success"] is rows[5]["result"]["success"] is False
    assert rows[6]["result"]["success"]
    assert rows[4]["game_seq"] == rows[5]["game_seq"]
    merge_game_log(session.game_dir)
    merged = [e for e in _rows(session.game_dir / "game.jsonl") if e["type"] == "tool_call"]
    assert sorted(e["call_id"] for e in merged) == sorted(e["call_id"] for e in rows + opponent)
    game = build_export(session.game_dir)
    tools = [e for e in game.llm_events if e.type == "tool_call"]
    assert len(tools) == len(rows + opponent)
    assert game.players[0].tool_calls_failed == 2
    assert len(game.decisions) == 11
    for d in game.decisions:
        source = game.llm_events[d.llm_event_indices[0]]
        assert game.snapshots[d.snapshot_index].seq == source.game_seq == d.action_seq
        assert all(game.llm_events[i].player == d.player for i in d.llm_event_indices)
    mulligan = game.decisions[1]
    assert mulligan.chosen_args == {"choice": "no"}
    assert [
        game.llm_events[i].mcp_seq for i in mulligan.llm_event_indices if game.llm_events[i].type == "tool_call"
    ] == [3, 4, 5, 6, 7]
    land = next(d for d in game.decisions if d.chosen_args == {"choice": "p14"})
    assert land.pilot_context and "p14" in land.pilot_context.playable_cards
    assert f"{a} plays Mountain" in land.subsequent_actions
    target = next(d for d in game.decisions if d.message == "Select any target")
    assert target.chosen_args == {"choice": "1"}
    assert f"{a} casts Lightning Bolt targeting {b} from hand" in target.subsequent_actions
    assert f"{b} has lost the game" in game.decisions[-1].subsequent_actions
    return rows, game


def _blunder_prompts(game, directory, overview):
    return [
        build_decision_prompt(
            overview=overview,
            decision=d,
            oracle_texts={},
            snapshots=game.snapshots,
            actions_by_turn=actions_by_turn(game.actions),
            num_players=len(game.players),
            all_actions=game.actions,
        )
        for d in extract_blunder_decisions(game, directory)
    ]


@pytest.fixture
def containers(monkeypatch):
    """Keep a record of only this test's seats, including those cancelled mid-call."""
    launched = []
    start_player = batch_coordination.start_player

    @contextmanager
    def observe(*args):
        with start_player(*args) as runner:
            if runner.sandbox is not None:
                inspect = subprocess.check_output(["docker", "inspect", runner.sandbox.container_id])
                launched.append((runner.seat, json.loads(inspect)[0]))
            yield runner

    monkeypatch.setattr(batch_coordination, "start_player", observe)
    yield launched
    assert launched
    remaining = subprocess.check_output(
        ["docker", "ps", "--all", "--quiet", "--no-trunc", "--filter=label=magebench.seat"], text=True
    ).splitlines()
    assert not set(remaining).intersection(config["Id"] for _, config in launched)


@golden_test("seat_runtime_sandbox")
def test_seat_runtime_sandbox(duel, containers, tmp_path, monkeypatch):
    a, b, play, _ = duel
    key = "host-only-inference-key"
    monkeypatch.setenv("OPENROUTER_API_KEY", key)
    monkeypatch.setenv("OTHER_SEAT", "not-the-player")
    monkeypatch.setenv("OPERATOR_SECRET", "private-operator")
    target = tmp_path / "spectator.log"
    target.write_text("private-spectator")
    send = httpx2.AsyncHTTPTransport.handle_async_request
    inference = []

    async def offline(transport, request):
        if request.url.host == "127.0.0.1":
            assert "authorization" not in request.headers
            return await send(transport, request)
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {key}"
        assert "x-guest" not in request.headers
        inference.append(json.loads(request.content))
        return httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, text="data: hello\n\ndata: [DONE]\n\n"
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", offline)
    probe = CLIENT.with_name("seat_probe.py").read_text()

    def command(mode):
        return ["python3", "-c", probe + "\n" + CLIENT.read_text(), mode, str(target)]

    first = replace(
        _external(a, "bolt", DECK_BOLT_AND_BURN),
        command=command("bolt"),
        inference=InferenceRoute("openrouter", "test/script"),
    )
    second = replace(_external(b, "pass", DECK_FILLER), command=command("pass"))
    session = play("isolated", external_players=[first, second])
    assert session.completed and session.winner == a, session.failure
    assert [r["model"] for r in inference] == ["test/script"]
    (seat, first_config), (opponent, second_config) = containers
    assert first_config["Id"] != second_config["Id"]
    for config in (first_config, second_config):
        assert all(secret not in json.dumps(config) for secret in (seat.endpoint, opponent.endpoint, key))
        host = config["HostConfig"]
        assert host["NetworkMode"] == "none" and not host["Binds"] and not host["Privileged"]
        assert host["ReadonlyRootfs"] and host["PidsLimit"] == 128
        assert host["Memory"] == host["MemorySwap"] == 1024**3
        assert host["NanoCpus"] == 1_000_000_000
    for player in (a, b):
        for suffix in ("external.log", "llm.jsonl", "llm_trace.jsonl"):
            log = (session.game_dir / f"{player}_{suffix}").read_text()
            assert all(secret not in log for secret in (seat.endpoint, opponent.endpoint, key, "private-spectator"))
    assert key not in json.dumps(game_export_to_jsonable(build_export(session.game_dir)))

    # Reopen the same seat after release. The old URL must return 410 even
    # through a fresh relay, and the guest must start with an empty workspace.
    retired = replace(first, command=command("revoked"), inference=None)
    with batch_coordination.start_player(retired, seat, REPO_ROOT, tmp_path) as runner:
        runner.drain(time.monotonic() + 20)
    assert len({config["Id"] for _, config in containers}) == 3


@golden_test("seat_runtime_cpu")
def test_seat_runtime_cpu(duel):
    a, b, play, _ = duel
    session = play(
        "pilot_vs_cpu",
        pilot_players=[_pilot(a, DECK_BOLT_AND_BURN)],
        cpu_players=[CpuPlayer(b, ai="COMPUTER_MAD", deck=DECK_FILLER)],
    )
    assert session.completed and session.winner == a, session.failure
    directory = session.game_dir
    assert json.loads((directory / "manifest.json").read_text())["seats"] == [a]
    assert list(directory.glob("seat-*-mcp.jsonl")) == [directory / "seat-0-mcp.jsonl"]
    assert list(directory.glob("*_llm_trace.jsonl")) == [directory / f"{a}_llm_trace.jsonl"]
    assert not (directory / f"{b}_cost.json").exists()
    game = build_export(directory)
    pilot, cpu = game.players
    assert game.winner == pilot.name == a
    assert cpu.name == b and cpu.harness.name == "xmage-mad"
    assert cpu.model is cpu.inference is cpu.total_cost_usd is None
    assert cpu.tool_calls_ok == cpu.tool_calls_failed == cpu.thinking_time_secs == 0
    assert {event.player for event in game.llm_events} == {a}
    assert {d.player for d in game.decisions} == {a}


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

    pilot_rows, pilot_game = _export_duel(mixed, a, b)
    direct_rows, direct_game = _export_duel(replayed, a, b)
    assert "private-signature" in json.dumps(trace)
    external_trace = (replayed.game_dir / f"{a}_llm_trace.jsonl").read_text()
    assert "private-command" in external_trace and "private-auth" not in external_trace
    for game in (pilot_game, direct_game):
        assert "private-" not in json.dumps(game_export_to_jsonable(game))
        keep = next(e for e in game.llm_events if e.type == "llm_response" and e.reasoning == "Keep.")
        assert keep.reasoning_status == "unavailable"
        assert keep.player == a
    pilot_choice = next(e for e in pilot_game.llm_events if e.type == "llm_response" and e.agent_turn == 2)
    assert pilot_choice.thinking == "We have lethal."
    assert pilot_choice.reasoning_status == "emitted"
    assert pilot_choice.reasoning_summary == "Choose to play first."
    assert pilot_choice.latency_ms >= 0
    opening = [direct_game.llm_events[i] for i in direct_game.decisions[0].llm_event_indices]
    (response,) = [e for e in opening if e.type == "llm_response"]
    assert response.reasoning_status == "summary" and response.reasoning_summary == pilot_choice.reasoning_summary
    assert response.usage.completion_tokens == 12 and response.usage.prompt_tokens is None
    assert [e.model_call_index for e in opening if e.type == "tool_call" and e.response_seq == response.seq] == [0, 1]
    assert [(e.activity, e.agent_session) for e in direct_game.llm_events if e.type == "agent_activity"] == [
        ("shell", 1),
        ("subagent", 1),
        ("compaction", 1),
        ("restart", 2),
    ]
    mulligan = [direct_game.llm_events[i] for i in direct_game.decisions[1].llm_event_indices]
    assert [e.activity for e in mulligan if e.type == "agent_activity"] == ["subagent", "compaction", "restart"]
    assert keep.agent_session == 2
    assert {row["rpc_id"] for row in direct_rows} == {1}
    for pilot, external, received, native in zip(pilot_rows[1:], direct_rows[1:], direct, calls, strict=True):
        assert pilot["model_call_id"] == native["call_id"]
        assert pilot["text"] == external["text"] == received["text"]
        assert pilot["result"] == external["result"] == received["data"]
    # Runner-specific event offsets, game names and model labels differ.
    # Compare the entire decision record and rendered prompts under the same overview.
    assert [replace(d, llm_event_indices=[]) for d in pilot_game.decisions] == [
        replace(d, llm_event_indices=[]) for d in direct_game.decisions
    ]
    overview = game_overview(pilot_game)
    assert _blunder_prompts(pilot_game, mixed.game_dir, overview) == _blunder_prompts(
        direct_game, replayed.game_dir, overview
    )


@golden_test("seat_runtime_cancel")
def test_seat_runtime_cancel(duel, game_service, monkeypatch, containers):
    a, b, play, stop = duel
    cancel = type(game_service).cancel
    active = []

    def observe_cancellation(service, game):
        seat = next(s for s in game.seats if s.name == a)
        active.append(seat.status())
        cancel(service, game)
        assert all(s.status().phase == "finished" for s in game.seats)

    monkeypatch.setattr(type(game_service), "cancel", observe_cancellation)
    failures = [
        ("exit", "exited before seat completion"),
        ("stall", "stalled on decision"),
        ("bad-trace", "exited with code 1"),
    ]
    for mode, error in failures:
        session = play(
            mode, pilot_players=[_pilot(b, DECK_FILLER)], external_players=[_external(a, mode, DECK_BOLT_AND_BURN)]
        )
        assert not session.completed and error in session.failure, session.failure
        if mode == "bad-trace":
            assert "UnicodeDecodeError" in (session.game_dir / f"{a}_external.log").read_text()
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
    assert [status.phase for status in active] == ["deciding"] * (len(failures) + 1)
    assert len(containers) == len(failures) + 1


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
    # Concession left the opening query unanswered. Its snapshot still belongs to the prompt.
    export = build_export(game.game_dir)
    opening = export.decisions[0]
    assert opening.message == "Select a starting player"
    assert export.snapshots[opening.snapshot_index].seq == opening.action_seq == 1
    assert opening.chosen_args == {}
    assert f"{a} wants to concede" in opening.subsequent_actions
