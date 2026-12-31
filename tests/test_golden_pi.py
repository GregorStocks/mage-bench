"""A real Pi SDK and Python pilot drive a Java Jumpstart game. Only inference is scripted."""

import json
import re
import sys
import time
from collections import Counter
from dataclasses import replace

import httpx2
import pytest

from magebench.cli.pi_duel import build_image, write_matchup
from magebench.game.export_game import build_export
from magebench.game.game_export_types import LlmUsage, game_export_to_jsonable
from magebench.orchestration.config import Config
from magebench.orchestration.game_processes import PythonRunner, start_player
from magebench.orchestration.game_service import Seat
from magebench.orchestration.orchestrator import run_orchestrator
from tests.golden_helpers import REPO_ROOT, assert_golden_export, assert_observer_log, extract_blunder_decisions
from tests.golden_test_identities import golden_test

DUEL = "pi_jumpstart"


@pytest.fixture(scope="session")
def pi_image(tmp_path_factory):
    return build_image(tmp_path_factory.mktemp("pi"))


def _cards(deck):
    cards = Counter()
    for line in deck.splitlines()[1:]:
        count, name = line.split(" ", 1)
        cards[name] += int(count)
    return cards


def _move(number, prompt):
    if number == 1:
        return "pass_priority", {}
    if "Select a starting player" in prompt:
        return "choose_action", {"choice": re.search(r"PiAgent \[id=(p\d+)\]", prompt)[1]}
    if "Message: Mulligan" in prompt:
        return "choose_action", {"choice": "no"}
    if "Message: Select attackers" in prompt:
        return "choose_action", {"attackers": "all"}
    for name in ("Mountain", "Lightning Elemental", "Boggart Brute", "Goblin Instigator", "Goblin Arsonist"):
        card = re.search(rf"{name} \[id=(p\d+), (land|cast)", prompt)
        if card:
            return "choose_action", {"choice": card[1]}
    return "pass_priority", {}


def _stream(body, seq, moves, *, prompt_tokens=100):
    """OpenRouter's streamed Chat Completions format, including usage on a separate frame."""
    calls = [
        {
            "index": index,
            "id": f"pi_{seq}_{index}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        for index, (name, args) in enumerate(moves)
    ]
    delta = {"role": "assistant", "tool_calls": calls} if calls else {"role": "assistant", "content": "Done."}
    if seq == 2:
        delta.update(reasoning="Check the opening decision.", content="Ready.")
    elif seq == 3:
        delta.update(
            reasoning="Keep the hand.",
            reasoning_details=[
                {"type": "reasoning.summary", "summary": "Keep the hand."},
                {"type": "reasoning.encrypted", "data": "private-encrypted"},
            ],
        )
    chunk = {"id": f"reply_{seq}", "object": "chat.completion.chunk", "created": 0, "model": body["model"]}
    usage = {
        "prompt_tokens": prompt_tokens,
        "prompt_tokens_details": {"cached_tokens": 30},
        "completion_tokens": 10,
        "completion_tokens_details": {"reasoning_tokens": 4},
        "total_tokens": prompt_tokens + 10,
        "cost": 0.001,
        "is_byok": False,
    }
    frames = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]},
        {"choices": [], "usage": usage},
    ]
    text = "".join(f"data: {json.dumps({**chunk, **frame})}\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx2.Response(200, text=text, headers={"Content-Type": "text/event-stream"})


def _rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@golden_test(DUEL)
def test_pi_jumpstart(game_service, tmp_path, pi_image, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-only")
    path = write_matchup(tmp_path, pi_image)
    deck = tmp_path / "Goblins+Lightning.dck"
    # The ordered golden deck also registers its sets in the shared Java service.
    ordered = (REPO_ROOT / "tests/decks/goblins_lightning.dck").read_text()
    assert _cards(deck.read_text()) == _cards(ordered)
    deck.write_text(ordered)
    game_request = Config.game_request

    def ordered_game(config, root, game_dir):
        assert config.skip_post_game_prompts
        game = game_request(config, root, game_dir)
        game.update(choosingPlayer=config.external_players[0].name, skipInitShuffling=True, timeoutSeconds=180)
        return game

    monkeypatch.setattr(Config, "game_request", ordered_game)
    prepare = PythonRunner.prepare

    def offline_pilot(runner, assignment):
        command = prepare(runner, assignment)
        assert runner.module == "pilot"
        return replace(command, argv=[sys.executable, "-m", "tests.fixtures.pi_opponent", *command.argv[3:]])

    monkeypatch.setattr(PythonRunner, "prepare", offline_pilot)
    requests = []
    send = httpx2.AsyncHTTPTransport.handle_async_request

    async def offline(transport, request):
        if request.url.host == "127.0.0.1":
            return await send(transport, request)
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        body = json.loads(request.content)
        requests.append(body)
        seq = len(requests)
        assert seq < 100, body["messages"][-1]
        moves = [_move(seq, body["messages"][-1]["content"])]
        if seq == 2:
            moves.insert(0, ("bash", {"command": "printf private-plan > plan && echo ready"}))
        elif seq == 3:
            moves.insert(0, ("read", {"path": "plan"}))
        return _stream(body, seq, moves)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", offline)
    result = run_orchestrator(Config(config_file=path, log_dir=tmp_path / "games"), REPO_ROOT, service=game_service)
    assert result.exit_code == 0, result.failures
    (session,) = result.sessions
    pilot, pi = session.config.agents
    assert session.completed and session.winner == pi.name
    game_dir = session.game_dir
    pilot_requests = [row["request"] for row in _rows(game_dir / "Pilot_llm_trace.jsonl") if "request" in row]
    assert result.blunder_costs[0] == 0
    assert result.pilot_costs[0] == pytest.approx(
        0.001 * len(requests) + (52 * 0.2 + 11 * 1.25) * len(pilot_requests) / 1e6
    )
    _check_requests(pilot, pi, pilot_requests, requests)
    _check_replay(pi, game_dir, requests)


def _check_requests(pilot, pi, pilot_requests, requests):
    assert pilot_requests
    for body in requests + pilot_requests:
        assert body["model"] == "openai/gpt-5.4-nano"
        assert body["max_tokens"] == 20000
        assert body["messages"][0]["content"].startswith(pilot.system_prompt)
        route = body.get("extra_body", body)
        assert route["provider"] == {"order": ["openai"], "allow_fallbacks": False}
        assert route["service_tier"] == "default"
        assert route["reasoning"] == {"effort": "low"}
    assert {t["function"]["name"] for t in requests[0]["tools"]} == {*pi.tools, "read", "write", "edit", "bash"}
    assert requests[2]["messages"][-2]["content"] == "ready\n"
    assert requests[3]["messages"][-2]["content"] == "private-plan"


def _check_recorded_calls(replay, game_dir, seat):
    calls = _rows(game_dir / f"seat-{seat}-mcp.jsonl")
    player = replay.players[seat].name
    events = [e for e in replay.llm_events if e.type == "tool_call" and e.player == player]
    assert calls[-1]["result"]["game_over"]
    for call, event in zip(calls, events, strict=True):
        assert call["type"] == "tool_call" and call["player"] == player
        assert (event.mcp_seq, event.game_seq) == (call["seq"], call["game_seq"])
        assert (event.tool, event.args) == (call["tool"], call["arguments"])
        assert json.loads(event.result) == call["result"]
    return calls


def _check_replay(pi, game_dir, requests):
    # An expired observer can miss the end even when the server and both seats finish.
    assert_observer_log(game_dir)
    replay = build_export(game_dir)
    assert replay.winner == pi.name and replay.deck_type == "Limited"
    assert not replay.errors
    _check_recorded_calls(replay, game_dir, 0)
    calls = _check_recorded_calls(replay, game_dir, 1)
    native = _rows(game_dir / "PiAgent_llm_trace.jsonl")
    assert len({r["record"]["session_id"] for r in native}) == 1
    for call in calls:
        response = native[call["response_seq"] - 1]["record"]
        assert call["model_call_id"] in response["model_call_ids"]
        if not call["result"].get("game_over"):
            message = requests[int(response["turn_id"])]["messages"][-1]
            assert message == {"role": "tool", "tool_call_id": call["model_call_id"], "content": call["text"]}
    attacks = [
        c for c in calls if c["result"].get("action_taken") == "batch_attack" and c["result"].get("action_pending")
    ]
    assert attacks
    for attack in attacks:
        assert attack["result"]["declared"] == [{"id": "all"}]
        assert attack["text"].startswith("## Combat result\nDeclared all eligible attackers.\n\n## ")
    assert len({player.competitor_key for player in replay.players}) == 2
    assert [player.harness.name for player in replay.players] == ["pilot", "pi"]
    assert replay.players[1].harness.version == pi.harness.version
    assert replay.players[0].harness.prompt_sha256 == replay.players[1].harness.prompt_sha256
    for player in replay.players:
        assert player.competitor_key and player.harness.max_output_tokens == 20000
        assert player.inference.provider == "openrouter" and player.inference.openrouter_provider == "openai"
        assert player.inference.billing == "api"
        assert (player.model, player.reasoning_effort) == ("openai/gpt-5.4-nano", "low")
        assert set(player.tools) == set(pi.tools)
        assert player.tool_calls_ok > 10 and player.tool_calls_failed == 0
    assert replay.players[1].total_cost_usd == pytest.approx(len(requests) * 0.001)
    events = [e for e in replay.llm_events if e.player == pi.name]
    responses = [e for e in events if e.type == "llm_response"]
    assert [e.agent_turn for e in responses] == list(range(1, len(requests) + 1))
    assert [e.activity for e in events if e.type == "agent_activity"] == ["shell", "tool"]
    assert responses[0].reasoning_status == "unavailable"
    assert responses[1].thinking == "Check the opening decision."
    assert responses[1].reasoning == "Ready." and responses[1].reasoning_status == "emitted"
    assert responses[2].reasoning_summary == "Keep the hand." and responses[2].reasoning_status == "summary"
    assert responses[2].thinking is None
    assert responses[1].usage == LlmUsage(prompt_tokens=100, completion_tokens=10, cached_tokens=30, reasoning_tokens=4)
    tools = [e for e in events if e.type == "tool_call"]
    assert [e.response_seq for e in tools] == [e.seq for e in responses]
    assert tools[1].model_call_index == 1
    opening = [replay.llm_events[i] for i in replay.decisions[0].llm_event_indices]
    assert responses[1] in opening and tools[1] in opening
    assert "private-encrypted" in json.dumps(native)
    assert "private-" not in json.dumps(game_export_to_jsonable(replay))
    decisions = extract_blunder_decisions(replay, game_dir)
    assert len(decisions) == len(replay.decisions) > 20
    assert {d.player for d in decisions if d.message.startswith("Mulligan")} == {p.name for p in replay.players}
    # The orchestrator names the log directory after the wall-clock start time.
    assert_golden_export(DUEL, replace(replay, id=DUEL))


@pytest.fixture
def pi_session(tmp_path, pi_image, monkeypatch):
    """Keep the real SDK, Docker entrypoint and relay. Script both HTTP peers."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-only")
    config = Config(config_file=write_matchup(tmp_path, pi_image))
    config.load_config()
    pi = replace(config.external_players[0], tools=["pass_priority", "get_game_state"])
    seat = Seat(pi.name, "worker", "http://127.0.0.1:19042/mcp/test-pi")
    tools = [
        {"name": name, "description": name, "inputSchema": {"type": "object", "properties": {}}} for name in pi.tools
    ]

    def play(case, chat, call):
        directory = tmp_path / case
        directory.mkdir()

        async def offline(_transport, request):
            body = json.loads(request.content)
            if request.url.host == "openrouter.ai":
                return chat(body)
            assert str(request.url) == seat.endpoint
            match body["method"]:
                case "initialize":
                    result = {"protocolVersion": "2024-11-05"}
                case "notifications/initialized":
                    assert "id" not in body
                    return httpx2.Response(202)
                case "tools/list":
                    result = {"tools": tools}
                case "tools/call":
                    assert request.extensions["timeout"]["read"] is None
                    result = call(body["params"]["_meta"])
                    if result is None:
                        return httpx2.Response(410)
                case _:
                    raise AssertionError(body)
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", offline)
        with start_player(pi, seat, REPO_ROOT, directory) as runner:
            runner.drain(time.monotonic() + 60)
        return _rows(directory / "PiAgent_llm.jsonl")

    return play


@golden_test("pi_protocol")
def test_pi_protocol(tmp_path, pi_session):
    def play(case):
        requests = []

        def chat(body):
            requests.append(body)
            assert len(requests) == 1, "Unexpected inference after a terminal response"
            moves = [] if case == "early" else [("bash", {"command": "true"}), ("pass_priority", {})]
            return _stream(body, 1, moves)

        def call(meta):
            assert meta == {"response_seq": 1, "model_call_id": "pi_1_1"}
            content = [] if case == "broken" else [{"type": "text", "text": "Eliminated."}]
            return {"content": content, "structuredContent": {"player_dead": True}}

        pi_session(case, chat, call)
        assert len(requests) == 1

    play("eliminated")
    for case, diagnostic in [("broken", "Invalid MCP tool result"), ("early", "Pi stopped before the game ended")]:
        with pytest.raises(RuntimeError, match="PiAgent exited with code 1"):
            play(case)
        assert diagnostic in (tmp_path / case / "PiAgent_external.log").read_text()


@golden_test("pi_compaction")
def test_pi_compaction(pi_session):
    requests = []
    calls = []

    def chat(body):
        requests.append(body)
        seq = len(requests)
        assert seq <= 7
        # Cross Pi's context threshold with enough history to actually summarize.
        tool = "get_game_state" if seq == 5 else "pass_priority"
        moves = [(tool, {})] if "tools" in body else []
        return _stream(body, seq, moves, prompt_tokens=390_000 if seq == 3 else 100)

    def call(meta):
        calls.append(meta)
        if len(calls) == 6:
            return None  # seat revoked
        text = "Pass again " * 10_000 if len(calls) == 1 else "Pass again"
        # The state read after compaction doesn't render a decision.
        state = {"action_pending": meta["response_seq"] != 5}
        return {"content": [{"type": "text", "text": text}], "structuredContent": state}

    events = pi_session("compact", chat, call)
    assert "tools" not in requests[3]
    assert events[3]["activity"] == "compaction" and events[3]["usage"]["prompt_tokens"] == 100
    assert events[3]["cost_usd"] == pytest.approx(0.001)
    assert events[-1]["cumulative_cost_usd"] == pytest.approx(0.007)
    assert [c["response_seq"] for c in calls] == [1, 2, 3, 5, 6, 7]
    assert [c["response_seq"] for c in calls if c.get("reset_card_references")] == [5, 6]
