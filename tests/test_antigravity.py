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
INIT = {
    "event": "init",
    "conversation_id": "private",
    "init": {"agent": "magebench", "permission_mode": "request-review", "model": "gemini-4-neon-high"},
}
PARAMS = {"ServerName": "game", "ToolName": "choose_action", "Arguments": {"index": 1}}
CONFIG = Path("configs/jumpstart-antigravity.json")


def usage(n):
    return {
        "input_tokens": n * 11,
        "cache_read_tokens": n * 16,
        "output_tokens": n * 7,
        "thinking_tokens": n * 4,
        "total_tokens": n * 18,
    }


def step(i, kind, state="DONE", **data):
    return {
        "event": "step_update",
        "step_update": {"conversation_id": "private", "step_index": i, "state": state, "step_type": kind, **data},
    }


def call(i, state, params=PARAMS):
    return step(i, "tool", state, tool_name="call_mcp_tool", tool_info={"name": "call_mcp_tool", "parameters": params})


def finish(n):
    return {
        "event": "result",
        "result": {"status": "SUCCESS", "conversation_id": "private", "response": "Done", "usage": usage(n)},
    }


def play(events, game=None):
    return agy.consume(map(json.dumps, events), ROUTE, game)


@pytest.fixture
def game(tmp_path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links, external_trace(tmp_path, "Gemini", ()) as capture:
        links.bind(str(tmp_path / "game.sock"))
        links.settimeout(1)
        yield agy.Game(["choose_action"], capture, links, tmp_path)


def test_correlate_repeated_choices_and_stream_text(game, tmp_path):
    def events():
        yield INIT
        yield step(0, "user_input")
        for i in (1, 3):
            yield step(i, "agent_response", usage=usage(1))
            yield call(i + 1, "ACTIVE")
            assert json.loads(game.links.recv(1024)) == [i, "choose_action", {"index": 1}, "private", i + 1]
            yield call(i + 1, "DONE")
        (tmp_path / "finished").write_text("")
        yield step(5, "agent_response", "ACTIVE", text_delta="Do")
        yield step(5, "agent_response", text_delta="ne", usage=usage(1))
        yield finish(3)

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
    assert "reasoning_summary" not in rows[0] and "thinking" not in rows[0]
    assert rows[0]["usage"] == {"prompt_tokens": 27, "completion_tokens": 7, "reasoning_tokens": 4, "cached_tokens": 16}


@pytest.mark.parametrize("meta_change", [{}, {"antigravity.google/conversation_id": "other"}, {"progressToken": "x:7"}])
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
        runner.send(json.dumps([3, "choose_action", {"index": 1}, "private", 2]).encode())
        if meta_change:
            with pytest.raises(ValueError, match="conversation step"):
                seat_mcp.forward(1, "/test", links, antigravity=True)
            connection.request.assert_not_called()
            return
        seat_mcp.forward(1, "/test", links, antigravity=True)
    sent = json.loads(connection.request.call_args.args[2])
    assert sent["params"]["_meta"] == {"response_seq": 3, "model_call_id": "x:2"}
    assert (tmp_path / "finished").is_file()


@pytest.mark.parametrize(
    ("events", "error"),
    [
        ([{**INIT, "init": {**INIT["init"], "model": "other"}}], "configuration"),
        ([INIT, step(1, "tool", tool_name="run_command")], "Unexpected Antigravity tool"),
        ([INIT, call(1, "ACTIVE")], "Unexpected Antigravity tool"),
        ([INIT, step(1, "agent_response", usage=usage(1)), call(2, "DONE")], "Unmatched"),
        (
            [INIT, step(1, "agent_response", usage=usage(1)), call(2, "ACTIVE", {**PARAMS, "ServerName": "other"})],
            "Unexpected Antigravity MCP",
        ),
        ([INIT, step(1, "agent_response", usage=usage(1)), call(2, "ACTIVE"), finish(1)], "Incomplete"),
        ([INIT, step(1, "agent_response", usage=usage(1)), finish(2)], "usage"),
        ([INIT, step(1, "agent_response", usage=usage(1)), finish(1)], "before completing"),
        ([INIT, step(1, "agent_response", usage=usage(1)), step(1, "agent_response", usage=usage(1))], "Out-of-order"),
        ([INIT, {**finish(0), "result": {**finish(0)["result"], "conversation_id": "wrong"}}], "conversation"),
    ],
)
def test_reject_bad_session(game, events, error):
    with pytest.raises((ValueError, RuntimeError), match=error):
        play(events, game)


@pytest.mark.parametrize(("error", "message"), [("RESOURCE_EXHAUSTED", "quota"), ("UNAUTHENTICATED", "agy login")])
def test_no_provider_details_in_failure(error, message):
    with pytest.raises(RuntimeError, match=message) as exc:
        play([{"event": "result", "result": {"status": "ERROR", "error": error + " private"}}])
    assert "private" not in str(exc.value)


def test_read_only_decision(monkeypatch, tmp_path):
    args = agy._agent(tmp_path, None)
    assert "/adapter.py" not in args and not (tmp_path / "mcp_config.json").exists()
    assert json.loads(agy._settings(None))["permissions"]["allow"] == []
    with pytest.raises(ValueError, match="Unexpected Antigravity tool"):
        play([INIT, step(1, "agent_response", usage=usage(1)), call(2, "ACTIVE")])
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
    assert set(agy._ENV) == {"HOME", "USER", "PATH"}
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
