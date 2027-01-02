"""Offline fixtures for Claude Code's completed stream-json blocks and MCP transport."""

import io
import json
import socket
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from magebench.cli.analysis import claude_decision
from magebench.game.agent_trace import external_trace
from magebench.orchestration.config import Config
from magebench.orchestration.game_finalization import write_game_meta
from magebench.pilot import claude, seat_mcp
from magebench.pilot.bridge_transport import SEAT_ENDPOINT
from magebench.pilot.cli_sandbox import Game

PLAN = claude.ClaudeRoute("claude-ai", "anthropic/claude-sonnet-5.6", "high")
OPUS = claude.ClaudeRoute("claude-ai", "anthropic/claude-opus-5.6", "high")
API = claude.ClaudeRoute("openrouter", PLAN.model, "medium")
INIT = {
    "type": "system",
    "subtype": "init",
    "claude_code_version": "2.1.358",
    "model": PLAN.model_id,
    "served_by_anthropic": True,
    "apiKeySource": "none",
    "permissionMode": "dontAsk",
    "mcp_servers": [{"name": "game", "status": "connected"}],
    "tools": ["mcp__game__choose_action"],
}
USAGE = {
    "inputTokens": 2,
    "outputTokens": 9,
    "cacheReadInputTokens": 4,
    "cacheCreationInputTokens": 7,
    "thinkingTokens": 5,
    "costUSD": 0.4,
    "costBasis": "list",
}
DONE = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "stop_reason": "end_turn",
    "permission_denials": [],
    "modelUsage": {PLAN.model_id: USAGE, "claude-haiku-5-5": USAGE},
    "result": "Done.",
}
CALL = {"type": "tool_use", "name": "mcp__game__choose_action", "id": "c1", "input": {"choice": "p7"}}
HEARTBEAT = {
    "type": "tool_progress",
    "tool_use_id": "c1-heartbeat-0",
    "parent_tool_use_id": "c1",
    "tool_name": "mcp__game__choose_action",
    "heartbeat": True,
    "elapsed_time_seconds": 30,
}
REPLY = {
    "type": "user",
    "message": {
        "content": [{"type": "tool_result", "tool_use_id": "c1", "content": [{"type": "text", "text": "Game over."}]}]
    },
}


def assistant(*blocks):
    return {"type": "assistant", "message": {"id": "msg1", "model": PLAN.model_id, "content": blocks}}


def play(events, game=None, route=PLAN):
    return claude.consume((json.dumps({"session_id": "private", **e}) for e in events), route, game)


@pytest.fixture
def game(tmp_path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links, external_trace(tmp_path, "Claude", ()) as capture:
        links.bind(str(tmp_path / "game.sock"))
        links.settimeout(1)
        yield Game(["choose_action"], capture, links, tmp_path)


def test_native_stream_and_secondary_usage(game, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    connection = MagicMock()
    reply = connection.getresponse.return_value.__enter__.return_value
    reply.status = 200
    content = REPLY["message"]["content"][0]["content"]
    reply.read.return_value = json.dumps({"result": {"content": content, "structuredContent": {"game_over": True}}})
    monkeypatch.setattr(seat_mcp, "HTTPConnection", lambda *_a, **_kw: connection)
    request = {
        "method": "tools/call",
        "params": {
            "name": "choose_action",
            "arguments": CALL["input"],
            "_meta": {"claudecode/toolUseId": "c1", "progressToken": 1},
        },
    }
    monkeypatch.setattr(seat_mcp.sys, "stdin", io.StringIO(json.dumps(request) + "\n"))

    def events():
        yield INIT
        yield assistant({"type": "thinking", "thinking": "Trade.", "signature": "secret"})
        yield assistant({"type": "redacted_thinking", "data": "secret"})
        yield assistant({"type": "text", "text": "Blocking."}, CALL)
        yield HEARTBEAT
        yield {**HEARTBEAT, "tool_use_id": "c1-heartbeat-1", "elapsed_time_seconds": 60}
        seat_mcp.forward(1, "/test", game.links, client="claude")
        sent = json.loads(connection.request.call_args.args[2])
        assert sent["params"] == {
            "name": "choose_action",
            "arguments": CALL["input"],
            "_meta": {"response_seq": 1, "model_call_id": "c1"},
        }
        assert json.loads(capsys.readouterr().out) == {"result": {"content": content}}
        assert game.finished
        yield REPLY
        yield {**DONE, "stop_reason": "tool_use", "terminal_reason": "hook_stopped", "result": ""}

    assert play(events(), game) == ""
    private = (tmp_path / "Claude_llm_trace.jsonl").read_text()
    assert "secret" not in private and "claude-haiku-5-5" in private
    public = (tmp_path / "Claude_llm.jsonl").read_text()
    assert all(s not in public for s in ("secret", "private", "claude-haiku", "cost_usd", "c1"))
    move, final = map(json.loads, public.splitlines())
    assert move["reasoning_summary"] == "Trade." and move["reasoning"] == "Blocking."
    assert final["activity"] == "tool" and "usage" not in move
    assert final["usage"] == {"prompt_tokens": 26, "completion_tokens": 18, "reasoning_tokens": 10, "cached_tokens": 8}


@pytest.mark.parametrize(
    ("events", "match"),
    [
        ([{**INIT, "tools": ["Bash"]}], "session"),
        ([{**INIT, "served_by_anthropic": False}], "route"),
        ([{**INIT, "model": "other"}], "route"),
        ([INIT, {**REPLY, "session_id": "other"}], "session"),
        ([INIT, HEARTBEAT], "progress"),
        ([INIT, assistant(CALL), {**HEARTBEAT, "parent_tool_use_id": "wrong"}], "progress"),
        ([INIT, assistant(CALL), {**HEARTBEAT, "tool_name": "mcp__game__pass_priority"}], "progress"),
        ([INIT, assistant(CALL), {**HEARTBEAT, "heartbeat": False}], "progress"),
        ([INIT, assistant(CALL), HEARTBEAT, DONE], "stopped"),
        ([INIT, assistant(CALL), REPLY, HEARTBEAT], "progress"),
        ([INIT, assistant(CALL, {**CALL, "id": "c2"})], "Overlapping"),
        ([INIT, assistant(CALL), REPLY, assistant(CALL)], "tool use"),
        ([INIT, assistant({**CALL, "name": "mcp__other__choose_action"})], "tool use"),
        ([INIT, REPLY], "Unmatched"),
        ([INIT, DONE], "stopped"),
        ([INIT, {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], "quota"),
        (
            [INIT, {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "isUsingOverage": True}}],
            "quota",
        ),
        ([INIT, {"type": "result", "is_error": True, "result": "401 secret"}], "authentication"),
        ([INIT, {"type": "assistant", "error": "rate_limit", "message": "secret"}], "quota"),
        ([INIT], "without a result"),
    ],
)
def test_refuse_incomplete_or_unsafe_session(events, match, game):
    with pytest.raises((RuntimeError, ValueError), match=match) as exc:
        play(events, game)
    assert "secret" not in str(exc.value)


def test_empty_summary_and_early_stop(game, tmp_path):
    def events():
        yield INIT
        yield assistant({"type": "thinking", "thinking": "", "signature": "secret"}, CALL)
        yield REPLY
        yield {**DONE, "terminal_reason": "hook_stopped", "stop_reason": "tool_use", "result": ""}

    with pytest.raises(RuntimeError, match="stopped"):
        play(events(), game)
    assert "reasoning_summary" not in (tmp_path / "Claude_llm.jsonl").read_text()


def test_claude_mcp_id_must_match(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    request = {
        "method": "tools/call",
        "params": {
            "name": "choose_action",
            "arguments": CALL["input"],
            "_meta": {"claudecode/toolUseId": "other", "progressToken": 1},
        },
    }
    monkeypatch.setattr(seat_mcp.sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    connection = MagicMock()
    monkeypatch.setattr(seat_mcp, "HTTPConnection", connection)
    runner, links = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with runner, links:
        runner.send(json.dumps([3, "choose_action", CALL["input"], "c1"]).encode())
        with pytest.raises(ValueError, match="tool use"):
            seat_mcp.forward(1, "/test", links, client="claude")
    connection.assert_not_called()


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unrelated")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://untrusted")
    monkeypatch.setenv("OPENROUTER_API_KEY", "capped")
    monkeypatch.setenv(SEAT_ENDPOINT, "private-url")
    monkeypatch.setattr(claude.shutil, "which", lambda _: "/bin/claude")
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: "2.1.358 (Claude Code)\n")
    status = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, json.dumps(status)))
    login = tmp_path / ".claude/.credentials.json"
    login.parent.mkdir()
    login.write_text("secret")
    return login, status


def test_game_routes_are_disjoint(cli, game):
    login, _ = cli
    args, env = claude.command(PLAN, game)
    assert args[args.index(str(login)) - 1] == "--ro-bind"
    assert args[args.index("--thinking-display") + 1] == "summarized"
    hook = json.loads(args[args.index("--settings") + 1])["hooks"]["PostToolUse"][0]
    assert hook["matcher"] == "mcp__game__.*" and "/link/finished" in hook["hooks"][0]["command"]
    assert args[args.index("--tools") + 1] == "" and args[-1] == "mcp__game__choose_action"
    assert args[args.index("--model") + 1] == "claude-sonnet-5-6"
    assert env[SEAT_ENDPOINT] == "private-url" and "private-url" not in str(args)
    assert not any(k.startswith(("ANTHROPIC", "OPENROUTER")) for k in env)
    assert json.loads(env["CLAUDE_CODE_EXTRA_BODY"]) == {
        "tool_choice": {"type": "auto", "disable_parallel_tool_use": True}
    }
    args, env = claude.command(API, game)
    assert str(login) not in str(args) and "capped" not in str(args)
    assert args[args.index("--model") + 1] == API.model
    assert env["ANTHROPIC_BASE_URL"] == "https://openrouter.ai/api"
    assert env["ANTHROPIC_API_KEY"] == "" and env["ANTHROPIC_AUTH_TOKEN"] == "capped"
    body = json.loads(env["CLAUDE_CODE_EXTRA_BODY"])
    assert body["provider"] == {"order": ["anthropic"], "allow_fallbacks": False}
    assert body["service_tier"] == "default" and body["tool_choice"]["disable_parallel_tool_use"]


def test_fail_closed_on_login_or_version(cli, monkeypatch):
    login, status = cli
    status["authMethod"] = "api_key"
    with pytest.raises(RuntimeError, match="auth login"):
        claude.command(PLAN, None)
    login.unlink()
    with pytest.raises(RuntimeError, match="auth login"):
        claude.command(PLAN, None)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        claude.command(API, None)
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: "different")
    with pytest.raises(ValueError, match="Expected Claude Code"):
        claude.command(PLAN, None)


@pytest.mark.usefixtures("cli")
def test_analysis_has_no_tools_or_seat(monkeypatch, capsys):
    args, env = claude.command(API, None)
    assert "--strict-mcp-config" in args and "--mcp-config" not in args and SEAT_ENDPOINT not in env
    init = {**INIT, "tools": [], "mcp_servers": [], "served_by_anthropic": False, "model": API.model}
    with pytest.raises(ValueError, match="tool use"):
        play([{**INIT, "tools": [], "mcp_servers": []}, assistant(CALL)])

    def evaluate(route, prompt):
        assert "Block" in prompt and "better_line" in prompt
        return play([init, {**DONE, "modelUsage": {API.model: USAGE}, "result": '{"annotation":null}'}], route=route)

    monkeypatch.setattr(claude_decision, "execute", evaluate)
    assert claude_decision.analyze(API, "Block") is None
    log = json.loads(capsys.readouterr().err)
    assert log["route"] == "openrouter" and log["modelUsage"][API.model]["thinkingTokens"] == 5
    assert "costUSD" not in log["modelUsage"][API.model]
    monkeypatch.setattr(claude_decision, "execute", lambda *_: '{"annotation":{"severity":"major"}}')
    with pytest.raises(ValueError, match="Malformed"):
        claude_decision.analyze(PLAN, "Block")


@pytest.mark.usefixtures("cli")
def test_opus_subscription_pins_the_served_model(game):
    args, _ = claude.command(OPUS, game)
    assert args[args.index("--model") + 1] == "claude-opus-5-6"
    with pytest.raises(ValueError, match="model"):
        play([{**INIT, "model": OPUS.model_id}, assistant(CALL)], game, route=OPUS)
    with pytest.raises(ValueError, match="Opus"):
        claude.ClaudeRoute("openrouter", OPUS.model, "high")


@pytest.mark.parametrize("route", [PLAN, API, OPUS])
def test_public_identity(tmp_path, project_root, route):
    source = json.loads(Path("configs/jumpstart-claude.json").read_text())
    for player in source["players"]:
        player["deck"] = "tests/decks/goblins_lightning.dck"
    assert source["players"][0]["model"] == OPUS.model
    source["players"][0].update(route=route.name, model=route.model)
    config = tmp_path / "game.json"
    config.write_text(json.dumps(source))
    game = Config(config_file=config)
    game.load_config()
    write_game_meta(tmp_path, game, project_root)
    seat = json.loads((tmp_path / "game_meta.json").read_text())["players"][0]
    assert seat["harness"]["name"] == "claude" and seat["harness"]["version"] == "2.1.358"
    assert seat["model"] == route.model
    assert seat["inference"] == (
        {"provider": "anthropic", "billing": "subscription"}
        if route.name == "claude-ai"
        else {"provider": "openrouter", "billing": "api", "openrouter_provider": "anthropic", "service_tier": "default"}
    )
