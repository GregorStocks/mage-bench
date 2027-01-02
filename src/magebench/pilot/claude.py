"""Run one pinned Claude Code conversation with a game seat or no tools."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from magebench.common.llm_cost import llm_base_url, pinned_openrouter_route
from magebench.game.agent_trace import external_trace
from magebench.game.competitors import Inference
from magebench.pilot.bridge_transport import SEAT_ENDPOINT
from magebench.pilot.cli_sandbox import ENV, HOME, Game, sandbox
from magebench.pilot.seat_mcp import SeatRevokedError, seat_events

CLAUDE_VERSION = "2.1.358"
_SONNET = "anthropic/claude-sonnet-5.6"
_SUBSCRIPTION_MODELS = {_SONNET: "claude-sonnet-5-6", "anthropic/claude-opus-5.6": "claude-opus-5-6"}
_PREFIX = "mcp__game__"
_LOGIN = ".claude/.credentials.json"
_SIGN_IN = "Run claude auth login on the host with an individual Claude subscription"


@dataclass(frozen=True)
class ClaudeRoute:
    name: str
    model: str
    effort: str

    def __post_init__(self) -> None:
        if self.effort not in ("medium", "high"):
            raise ValueError("Expected medium or high effort")
        if self.name == "claude-ai" and self.model in _SUBSCRIPTION_MODELS:
            return
        if self.name == "openrouter" and self.model == _SONNET:
            return
        raise ValueError("Expected Claude Sonnet 5.6 on claude-ai or openrouter, or Opus 5.6 on claude-ai")

    @property
    def model_id(self) -> str:
        return _SUBSCRIPTION_MODELS[self.model] if self.name == "claude-ai" else self.model

    @property
    def inference(self) -> Inference:
        if self.name == "claude-ai":
            return Inference(provider="anthropic", billing="subscription")
        return Inference.api("openrouter", "anthropic")


def _router_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key or not key.strip():
        raise ValueError("OpenRouter requires OPENROUTER_API_KEY")
    return key


def command(route: ClaudeRoute, game: Game | None) -> tuple[list[str], dict[str, str]]:
    cli = shutil.which("claude")
    if not cli:
        raise RuntimeError(f"Install Claude Code {CLAUDE_VERSION}")
    box = sandbox(cli, "/claude")
    env = dict(ENV, DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", ENABLE_TOOL_SEARCH="false")
    version = subprocess.check_output([*box, "/claude", "--version"], env=env, text=True, timeout=15)
    if version.strip() != f"{CLAUDE_VERSION} (Claude Code)":
        raise ValueError(f"Expected Claude Code {CLAUDE_VERSION}")
    extra: dict = {}
    if route.name == "claude-ai":
        login = Path.home() / _LOGIN
        if not login.is_file():
            raise RuntimeError(_SIGN_IN)
        box.extend(["--ro-bind", str(login), f"{HOME}/{_LOGIN}"])
        check = subprocess.run(
            [*box, "/claude", "auth", "status", "--json"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        if check.returncode:
            raise RuntimeError(_SIGN_IN)
        status = json.loads(check.stdout)
        if (
            status["loggedIn"] is not True
            or status["authMethod"] != "claude.ai"
            or status["apiProvider"] != "firstParty"
            or status["subscriptionType"] not in ("pro", "max", "ultra")
        ):
            raise RuntimeError(_SIGN_IN)
    else:
        env.update(
            ANTHROPIC_BASE_URL=llm_base_url("openrouter").removesuffix("/v1"),
            ANTHROPIC_AUTH_TOKEN=_router_key(),
            ANTHROPIC_API_KEY="",
        )
        extra.update(pinned_openrouter_route("anthropic"))
    args = [
        "/claude",
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--thinking-display",
        "summarized",
        "--model",
        route.model_id,
        "--effort",
        route.effort,
        "--restricted",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--no-chrome",
        "--permission-mode",
        "dontAsk",
        "--strict-mcp-config",
        "--tools",
        "",
    ]
    if game is not None:
        # Each decision depends on the preceding result, even when the CLI
        # could queue multiple MCP calls from a single assistant message.
        extra["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        box.extend(
            [
                "--ro-bind",
                str(Path(__file__).with_name("seat_mcp.py")),
                "/adapter.py",
                "--bind",
                str(game.directory),
                "/link",
            ]
        )
        # Keep the scoped endpoint off argv. The CLI expands the variable when starting MCP.
        env[SEAT_ENDPOINT] = os.environ[SEAT_ENDPOINT]
        server = {
            "command": "/usr/bin/python3",
            "args": ["-I", "/adapter.py", "--claude"],
            "env": {SEAT_ENDPOINT: "${" + SEAT_ENDPOINT + "}"},
        }
        # The adapter sets the marker before replying. Stop the CLI on that
        # result, without another model request or a move on a closed seat.
        stop = """if test -f /link/finished; then echo '{"continue":false,"stopReason":"Game over"}'; fi"""
        hook = {"matcher": "mcp__game__.*", "hooks": [{"type": "command", "command": stop}]}
        args.extend(
            [
                "--settings",
                json.dumps({"hooks": {"PostToolUse": [hook]}}),
                "--mcp-config",
                json.dumps({"mcpServers": {"game": server}}),
                "--allowedTools",
                *(_PREFIX + t for t in game.tools),
            ]
        )
    if extra:
        env["CLAUDE_CODE_EXTRA_BODY"] = json.dumps(extra)
    return box + args, env


def _failure(event: dict) -> None:
    # Never echo provider diagnostics or account details.
    error = json.dumps([event.get(key) for key in ("error", "api_error_status", "result", "errors")]).lower()
    if any(s in error for s in ("quota", "rate_limit", "rate limit", "429", "usage limit")):
        raise RuntimeError("Claude Code quota or rate limit reached")
    if any(s in error for s in ("authentication", "login", "sign in", "401", "api key")):
        raise RuntimeError("Claude Code authentication failed for the selected route")
    raise RuntimeError("Claude Code inference failed")


def _usage(models: dict) -> dict[str, int]:
    def total(key: str) -> int:
        return sum(m[key] for m in models.values())

    return {
        "prompt_tokens": total("inputTokens") + total("cacheReadInputTokens") + total("cacheCreationInputTokens"),
        "cached_tokens": total("cacheReadInputTokens"),
        "completion_tokens": total("outputTokens"),
        "reasoning_tokens": total("thinkingTokens"),
    }


def consume(lines: Iterable[str], route: ClaudeRoute, game: Game | None) -> str:
    session = None
    messages: list[str] = []
    summaries: list[str] = []
    pending = None
    terminal = None
    seen: set[str] = set()
    message_id = None

    def response(boundary: dict) -> int:
        fields = {}
        for parts, name in ((messages, "assistant_text"), (summaries, "reasoning_summary")):
            if any(part.strip() for part in parts):
                fields[name] = "\n".join(parts)
        assert game is not None and session is not None
        seq = game.emit(
            session,
            "llm_response",
            {"message_id": message_id, "messages": messages, "summaries": summaries, **boundary},
            **fields,
        )
        messages.clear()
        summaries.clear()
        return seq

    for line in lines:
        event = json.loads(line)
        kind = event["type"]
        if event.get("is_error") or event.get("error"):
            _failure(event)
        if kind == "system" and event["subtype"] == "init":
            tools = [] if game is None else [_PREFIX + t for t in game.tools]
            servers = [(s["name"], s["status"]) for s in event["mcp_servers"]]
            if (
                session is not None
                or not event["session_id"]
                or event["model"] != route.model_id
                or event["claude_code_version"] != CLAUDE_VERSION
                or event["served_by_anthropic"] is not (route.name == "claude-ai")
                or event["apiKeySource"] != "none"
                or event["permissionMode"] != "dontAsk"
                or sorted(event["tools"]) != sorted(tools)
                or servers != ([] if game is None else [("game", "connected")])
            ):
                raise ValueError("Unexpected Claude Code session, route or tools")
            session = event["session_id"]
            continue
        if not session or event["session_id"] != session:
            raise ValueError("Unexpected Claude Code session")
        if kind == "rate_limit_event":
            info = event["rate_limit_info"]
            if info["status"] == "rejected" or info.get("isUsingOverage"):
                raise RuntimeError("Claude Code quota or rate limit reached")
        elif kind == "assistant":
            message = event["message"]
            if message["model"] != route.model_id:
                raise ValueError("Unexpected Claude Code model")
            message_id = message["id"]
            for block in message["content"]:
                match block["type"]:
                    case "thinking":
                        # Only the requested display summary, never its signature.
                        summaries.append(block["thinking"])
                    case "redacted_thinking":
                        continue
                    case "text":
                        messages.append(block["text"])
                    case "tool_use":
                        tool = block["name"].removeprefix(_PREFIX)
                        call_id = block["id"]
                        if (
                            game is None
                            or game.finished
                            or not block["name"].startswith(_PREFIX)
                            or tool not in game.tools
                            or call_id in seen
                        ):
                            raise ValueError("Unexpected Claude Code tool use")
                        if pending is not None:
                            raise ValueError("Overlapping Claude Code tool use")
                        seen.add(call_id)
                        pending = (call_id, block["name"])
                        args = block["input"]
                        seq = response({"tool_use": {"id": call_id, "name": tool, "input": args}})
                        game.link([seq, tool, args, call_id])
                    case _:
                        raise ValueError("Unexpected Claude Code assistant block")
        elif kind == "tool_progress":
            # A blocked pass_priority can span the opponent's entire turn.
            # The CLI sends a heartbeat every 30s until the actual tool result.
            if event.get("heartbeat") is not True or pending != (
                event.get("parent_tool_use_id"),
                event.get("tool_name"),
            ):
                raise ValueError("Unexpected Claude Code tool progress")
        elif kind == "user":
            for result in event["message"]["content"]:
                if (
                    result["type"] != "tool_result"
                    or pending is None
                    or result["tool_use_id"] != pending[0]
                    or result.get("is_error")
                ):
                    raise ValueError("Unmatched or failed Claude Code tool result")
                assert game is not None
                completion = {"tool_use_id": result["tool_use_id"], "content": result["content"]}
                if game.finished:
                    terminal = completion
                else:
                    game.emit(session, "tool", completion)
                pending = None
        elif kind == "result":
            if (
                event["subtype"] != "success"
                or event["permission_denials"]
                or pending is not None
                or (game is not None and (terminal is None or event["terminal_reason"] != "hook_stopped"))
                or (game is None and event["stop_reason"] != "end_turn")
            ):
                raise RuntimeError("Claude Code stopped before completing the assignment")
            models = event["modelUsage"]
            if route.model_id not in models or (game is None and not event["result"].strip()):
                raise ValueError("Missing Claude Code usage or final message")
            keys = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "thinkingTokens")
            counts = {model: {key: usage[key] for key in keys} for model, usage in models.items()}
            usage_record = {"route": route.name, "modelUsage": counts}
            if game is None:
                # Keep the structured verdict on stdout machine-readable.
                print(json.dumps(usage_record), file=sys.stderr)
            else:
                assert terminal is not None
                game.emit(session, "tool", {**terminal, **usage_record}, usage=_usage(counts))
            return str(event["result"])
        elif kind != "system":
            raise ValueError("Unexpected Claude Code event")
    raise RuntimeError("Claude Code exited without a result")


def execute(
    route: ClaudeRoute, prompt: str, *, tools: list[str] | None = None, capture: Callable[[str], int] | None = None
) -> str:
    if (tools is None) != (capture is None):
        raise ValueError("Claude Code needs a traced seat or a read-only task")
    with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links:
        game = None
        if tools is not None and capture is not None:
            links.bind(str(Path(directory) / "runner.sock"))
            game = Game(tools, capture, links, Path(directory))
        args, env = command(route, game)
        with subprocess.Popen(
            args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        ) as proc:
            assert proc.stdout and proc.stdin
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
                lines = iter(proc.stdout) if game is None else seat_events(proc.stdout.fileno(), links)
                result = consume(lines, route, game)
                if proc.wait(timeout=15):
                    raise RuntimeError("Claude Code exited with an error")
                return result
            finally:
                if proc.poll() is None:
                    proc.kill()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--route", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--objective", required=True)
    parser.add_argument("--tools", nargs="+", required=True)
    args = parser.parse_args()
    route = ClaudeRoute(args.route, args.model, args.effort)
    secrets: tuple[str, ...] = (os.environ[SEAT_ENDPOINT],)
    if route.name == "openrouter":
        secrets += (_router_key(),)
    with external_trace(args.game_dir, args.username, secrets) as capture:
        try:
            execute(route, args.objective, tools=args.tools, capture=capture)
        except SeatRevokedError:
            return


if __name__ == "__main__":
    main()
