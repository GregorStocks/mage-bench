"""Exercise the agy 1.6.7 wire format without a login, CLI, network or inference."""

import io
import json
import socket
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from magebench.cli.analysis import antigravity_decision
from magebench.game.agent_trace import external_trace
from magebench.orchestration.config import Config
from magebench.orchestration.game_finalization import write_game_meta
from magebench.pilot import antigravity as agy
from magebench.pilot import seat_mcp

ROUTE = agy.AntigravityRoute("google-ai", "google/gemini-4-neon", "high")
INIT = {"id": 1, "result": {"protocolVersion": 1}}
START = {"id": 2, "result": {"sessionId": "private", "models": {"availableModels": [{"modelId": ROUTE.model_id}]}}}
READY = {"id": 3, "result": {}}
FINISH = {
    "id": 4,
    "result": {
        "stopReason": "end_turn",
        "usage": {"inputTokens": 11, "cachedReadTokens": 16, "outputTokens": 7, "thoughtTokens": 4},
    },
}
PARAMS = {"ServerName": "game", "ToolName": "choose_action", "Arguments": {"index": 1}}
CONFIG = Path("configs/jumpstart-antigravity.json")


def update(kind, **fields):
    return {"method": "session/update", "params": {"sessionId": "private", "update": {"sessionUpdate": kind, **fields}}}


def chunk(kind, text):
    return update(kind, content={"type": "text", "text": text})


def call(i, *, done=False, params=PARAMS):
    return update(
        "tool_call_update" if done else "tool_call",
        toolCallId=f"c{i}",
        name="call_mcp_tool",
        status="completed" if done else "in_progress",
        rawInput=params,
        rawOutput="result",
    )


def play(events, game=None):
    stdin = io.StringIO()
    result = agy.converse(stdin, map(json.dumps, events), ROUTE, "Play", game)
    requests = [json.loads(line) for line in stdin.getvalue().splitlines()]
    assert [r["method"] for r in requests] == ["initialize", "session/new", "session/set_model", "session/prompt"]
    assert requests[2]["params"] == {"sessionId": "private", "modelId": ROUTE.model_id}
    return result


@pytest.fixture
def game(tmp_path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links, external_trace(tmp_path, "Gemini", ()) as capture:
        links.bind(str(tmp_path / "game.sock"))
        links.settimeout(1)
        yield agy.Game(["choose_action"], capture, links, tmp_path)


def test_correlate_repeated_choices_and_stream_text(game, tmp_path):
    def events():
        yield from (INIT, START, READY)
        yield update("usage_update", used=1024, size=1048576)
        yield chunk("agent_thought_chunk", "Block ")
        yield chunk("agent_thought_chunk", "the attacker.")
        yield chunk("agent_message_chunk", "Playing.")
        for i in (1, 3):
            yield call(i)
            assert json.loads(game.links.recv(1024)) == [i, "choose_action", {"index": 1}, "private", f"c{i}"]
            yield call(i, done=True)
        (tmp_path / "finished").write_text("")
        yield chunk("agent_message_chunk", "Do")
        yield chunk("agent_message_chunk", "ne")
        yield FINISH

    assert play(events(), game) == "Done"
    rows = [json.loads(line) for line in (tmp_path / "Gemini_llm.jsonl").read_text().splitlines()]
    assert [r["type"] for r in rows] == [
        "llm_response",
        "agent_activity",
        "llm_response",
        "agent_activity",
        "llm_response",
    ]
    assert rows[-1]["reasoning"] == "Done"
    assert "private" not in json.dumps(rows)
    assert rows[0]["reasoning_summary"] == "Block the attacker." and rows[0]["reasoning"] == "Playing."
    assert "reasoning_summary" not in rows[2] and "reasoning" not in rows[2]
    assert sum("usage" in row for row in rows) == 1
    assert rows[-1]["usage"] == {
        "prompt_tokens": 27,
        "completion_tokens": 7,
        "reasoning_tokens": 4,
        "cached_tokens": 16,
    }


@pytest.mark.parametrize("meta_change", [{}, {"antigravity.google/conversation_id": "other"}])
def test_bridge_matches_native_call_before_forwarding(tmp_path, monkeypatch, meta_change):
    monkeypatch.chdir(tmp_path)
    meta = {"progressToken": "x:2", "antigravity.google/conversation_id": "private", **meta_change}
    request = {
        "id": 4,
        "method": "tools/call",
        "params": {"name": "choose_action", "arguments": {"index": 1}, "_meta": meta},
    }
    monkeypatch.setattr(seat_mcp.sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    connection = MagicMock()
    reply = connection.getresponse.return_value.__enter__.return_value
    reply.status = 200
    reply.read.return_value = json.dumps({"result": {"content": [], "structuredContent": {"game_over": True}}})
    monkeypatch.setattr(seat_mcp, "HTTPConnection", lambda *_a, **_kw: connection)
    runner, links = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with runner, links:
        runner.send(json.dumps([3, "choose_action", {"index": 1}, "private", "c1"]).encode())
        if meta_change:
            with pytest.raises(ValueError, match="conversation"):
                seat_mcp.forward(1, "/test", links, client="antigravity")
            connection.request.assert_not_called()
            return
        seat_mcp.forward(1, "/test", links, client="antigravity")
    sent = json.loads(connection.request.call_args.args[2])
    assert sent["params"]["_meta"] == {"response_seq": 3, "model_call_id": "c1"}
    assert (tmp_path / "finished").is_file()


@pytest.mark.parametrize(
    ("events", "error"),
    [
        ([update("tool_call", name="run_command")], "Unexpected Antigravity tool"),
        ([call(1, done=True)], "Unmatched"),
        ([call(1), call(2, done=True)], "Unmatched"),
        ([call(1, params={**PARAMS, "ServerName": "other"})], "Unexpected Antigravity MCP"),
        ([call(1), FINISH], "before completing"),
        ([call(1), call(1, done=True), call(1)], "duplicate"),
        ([FINISH], "before completing"),
        ([{"method": "session/update", "params": {"sessionId": "other"}}], "conversation"),
        ([{"method": "session/request_permission", "id": 9}], "Unexpected Antigravity request"),
        (
            [
                update(
                    "config_option_update",
                    configOptions=[
                        {"id": "model", "currentValue": "wrong"},
                        {"id": "thought_level", "currentValue": "high"},
                    ],
                )
            ],
            "model change",
        ),
    ],
)
def test_reject_bad_session(game, events, error):
    with pytest.raises((ValueError, RuntimeError), match=error):
        play([INIT, START, READY, *events], game)


def test_reject_unavailable_model():
    with pytest.raises(ValueError, match="unavailable"):
        play([INIT, {"id": 2, "result": {"sessionId": "private", "models": {"availableModels": []}}}])


@pytest.mark.parametrize(("error", "message"), [("RESOURCE_EXHAUSTED", "quota"), ("UNAUTHENTICATED", "agy login")])
def test_no_provider_details_in_failure(error, message):
    with pytest.raises(RuntimeError, match=message) as exc:
        play([{"id": 1, "error": {"message": error + " private"}}])
    assert "private" not in str(exc.value)


def test_read_only_decision(monkeypatch, tmp_path):
    args = agy._agent(tmp_path, None)
    assert "/adapter.py" not in args and not (tmp_path / "mcp_config.json").exists()
    assert json.loads(agy._settings(None))["permissions"]["allow"] == []
    with pytest.raises(ValueError, match="Unexpected Antigravity tool"):
        play([INIT, START, READY, call(2)])
    answer = '{"annotation":null}'
    monkeypatch.setattr(antigravity_decision, "execute", lambda _route, _prompt: answer)
    assert antigravity_decision.analyze(ROUTE, "board") is None
    for bad in ('{"annotation":null}{"annotation":null}', '{"annotation":{"severity":"minor"}}'):
        monkeypatch.setattr(antigravity_decision, "execute", lambda _route, _prompt, text=bad: text)
        with pytest.raises(ValueError, match=r"Extra data|Malformed Antigravity"):
            antigravity_decision.analyze(ROUTE, "board")


def test_no_host_config_credit_overages_or_api_key(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(agy.shutil, "which", lambda _: "/bin/agy")
    with pytest.raises(RuntimeError, match="agy login"):
        agy._sandbox()
    login = tmp_path / agy._LOGIN
    login.parent.mkdir(parents=True)
    login.write_text("private")
    login.with_name(login.name + "-session").write_text("")
    box = agy._sandbox()
    assert str(tmp_path) not in box and str(login) in box and "private" not in str(box)
    assert box[box.index(str(login)) - 1] == "--ro-bind"
    assert set(agy.ENV) == {"HOME", "USER", "PATH"}
    settings = json.loads(agy._settings(["pass_priority"]))
    assert settings["useG1Credits"] is False
    assert settings["permissions"]["allow"] == ["mcp(game/pass_priority)"]
    assert "command(*)" in settings["permissions"]["deny"]
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: "9.9.9")
    with pytest.raises(ValueError, match="Expected agy"):
        agy.execute(ROUTE, "board")
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: agy.AGY_VERSION)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: subprocess.CompletedProcess([], 1))
    with pytest.raises(RuntimeError, match="agy login"):
        agy.execute(ROUTE, "board")


def test_subscription_metadata(tmp_path, project_root):
    source = json.loads(CONFIG.read_text())
    for player in source["players"]:
        player["deck"] = "tests/decks/goblins_lightning.dck"
    config = tmp_path / "config.json"
    config.write_text(json.dumps(source))
    game = Config(config_file=config)
    game.load_config()
    write_game_meta(tmp_path, game, project_root)
    agent = json.loads((tmp_path / "game_meta.json").read_text())["players"][0]
    assert agent["type"] == "external" and agent["model"] == ROUTE.model and agent["reasoning_effort"] == "high"
    assert agent["harness"]["name"] == "antigravity" and agent["harness"]["version"] == agy.AGY_VERSION
    assert agent["inference"] == {"provider": "gemini", "billing": "subscription"}


@pytest.mark.parametrize(
    "edit", [{"route": "openrouter"}, {"model": "other"}, {"command": "sh"}, {"reasoningEffort": "max"}]
)
def test_reject_other_routes_and_flags(tmp_path, edit):
    source = json.loads(CONFIG.read_text())
    source["players"][0].update(edit)
    config = tmp_path / "bad.json"
    config.write_text(json.dumps(source))
    with pytest.raises(ValueError, match=r"Antigravity requires|Expected google-ai"):
        Config(config_file=config).load_config()


def test_game_exposes_only_seat_server_and_selected_schemas(tmp_path):
    args = agy._agent(tmp_path, ["choose_action", "pass_priority"])
    assert "/adapter.py" in args
    servers = json.loads((tmp_path / "mcp_config.json").read_text())["mcpServers"]
    assert servers == {"game": {"command": "/usr/bin/python3", "args": ["-I", "/adapter.py", "--antigravity"]}}
    agent = (tmp_path / "magebench.md").read_text()
    assert "excludeDefaultComponents: true" in agent and "tools: []" in agent
    assert [t["name"] for t in json.loads(agent.splitlines()[-1])] == ["choose_action", "pass_priority"]


def test_structured_verdict_preserves_all_four_fields(monkeypatch):
    verdict = {"severity": "major", "description": "Lethal attack", "action_taken": "No blocks", "better_line": "Block"}

    def evaluate(route, prompt):
        assert route == ROUTE and "attacking 3/1" in prompt
        return json.dumps({"annotation": verdict})

    monkeypatch.setattr(antigravity_decision, "execute", evaluate)
    assert antigravity_decision.analyze(ROUTE, "An attacking 3/1 is unblocked at two life.") == verdict
