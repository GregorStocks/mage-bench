"""One isolated Antigravity CLI conversation per game or read-only evaluation."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from magebench.common.json5_utils import loads_json5
from magebench.game.agent_trace import external_trace
from magebench.game.competitors import Inference
from magebench.pilot.bridge_transport import SEAT_ENDPOINT
from magebench.pilot.seat_mcp import SeatRevokedError, seat_events

AGY_VERSION = "1.6.7"
_HOME = "/home/seat"
_CONFIG = _HOME + "/.gemini/config"
_ENV = {"HOME": _HOME, "USER": "seat", "PATH": "/usr/bin:/bin"}
_LOGIN = ".gemini/antigravity-cli/antigravity-oauth-token-unified"


@dataclass(frozen=True)
class AntigravityRoute:
    name: str
    model: str
    effort: str

    def __post_init__(self) -> None:
        if (
            self.name != "google-ai"
            or self.model != "google/gemini-4-neon"
            or self.effort not in ("medium", "high", "xhigh")
        ):
            raise ValueError("Expected google-ai, google/gemini-4-neon and medium, high or xhigh effort")

    @property
    def model_id(self) -> str:
        return f"{self.model.removeprefix('google/')}-{self.effort}"

    @property
    def inference(self) -> Inference:
        return Inference(provider="gemini", billing="subscription")


def _sandbox() -> list[str]:
    # Only the official CLI uses its existing login. Do not inherit host projects,
    # API keys, MCP servers, plugins, shell settings or a shared language server.
    cli = shutil.which("agy")
    if not cli:
        raise RuntimeError(f"Install Antigravity CLI {AGY_VERSION}")
    args = [
        "bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--share-net",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",  # noqa: S108 - empty tmpfs inside a private mount namespace
        "--tmpfs",
        "/home",
        "--dir",
        _HOME + "/game",
        "--chdir",
        _HOME + "/game",
        "--ro-bind",
        cli,
        "/agy",
    ]
    for path in ("/etc/ssl/certs/ca-certificates.crt", "/etc/resolv.conf", "/etc/hosts"):
        args.extend(["--ro-bind", path, path])
    for file in (_LOGIN, _LOGIN + "-session"):
        login = Path.home() / file
        if not login.is_file():
            raise RuntimeError("Run agy login on the host before using Antigravity")
        args.extend(["--ro-bind", str(login), f"{_HOME}/{file}"])
    return args


def _agent(work: Path, tools: list[str] | None) -> list[str]:
    role = "Evaluate only the supplied Magic decision. No tools."
    mounts = []
    if tools is not None:
        # agy normally reads each tool schema with read_file. Keep file access
        # denied and give it the generated definitions for this seat directly.
        path = Path(__file__).resolve().parents[3] / "website/src/data/mcp-tools.json5"
        definitions = {t["name"]: t for t in loads_json5(path.read_text())}
        role = (
            "Play Magic using only call_mcp_tool with ServerName game, ToolName from the list "
            "and Arguments matching its inputSchema. Use {} for no arguments.\n"
            + json.dumps([definitions[t] for t in tools])
        )
        config = work / "mcp_config.json"
        server = {"command": "/usr/bin/python3", "args": ["-I", "/adapter.py", "--antigravity"]}
        config.write_text(json.dumps({"mcpServers": {"game": server}}))
        mounts = [
            "--ro-bind",
            str(config),
            _CONFIG + "/mcp_config.json",
            "--ro-bind",
            str(Path(__file__).with_name("seat_mcp.py")),
            "/adapter.py",
            "--bind",
            str(work / "link"),
            "/link",
        ]
    agent = work / "magebench.md"
    agent.write_text(
        "---\nname: magebench\ndescription: Magic decision task\n"
        "excludeDefaultComponents: true\ntools: []\n---\n" + role + "\n"
    )
    return [*mounts, "--ro-bind", str(agent), _CONFIG + "/agents/magebench.md"]


def _settings(tools: list[str] | None) -> str:
    return json.dumps(
        {
            "useG1Credits": False,
            "toolPermission": "request-review",
            "permissions": {
                "allow": [] if tools is None else [f"mcp(game/{t})" for t in tools],
                "deny": ["read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "command(*)"],
            },
        }
    )


def _usage(raw: dict) -> dict[str, int]:
    # Antigravity reports cache reads separately from uncached input.
    return {
        "prompt_tokens": raw["inputTokens"] + raw["cachedReadTokens"],
        "cached_tokens": raw["cachedReadTokens"],
        "completion_tokens": raw["outputTokens"],
        "reasoning_tokens": raw["thoughtTokens"],
    }


def _failure(result: dict) -> None:
    # Provider diagnostics can contain private account and transport details.
    error = json.dumps(result.get("error", result)).lower()
    if any(k in error for k in ("quota", "resource_exhausted", "rate limit", "429")):
        raise RuntimeError("Antigravity quota or rate limit reached")
    if any(k in error for k in ("unauthenticated", "login", "sign in", "401")):
        raise RuntimeError("Run agy login on the host before using Antigravity")
    raise RuntimeError("Antigravity inference failed")


@dataclass
class Game:
    tools: list[str]
    capture: Callable[[str], int]
    links: socket.socket
    directory: Path

    def dispatch(self, response: int, session: str, call_id: str, params: dict) -> None:
        tool = params["ToolName"]
        if params["ServerName"] != "game" or tool not in self.tools or self.finished:
            raise ValueError("Unexpected Antigravity MCP call")
        link = [response, tool, params["Arguments"], session, call_id]
        self.links.sendto(json.dumps(link).encode(), str(self.directory / "game.sock"))

    @property
    def finished(self) -> bool:
        return (self.directory / "finished").is_file()


def _rpc(stdin: IO[str], request: int, method: str, **params: object) -> None:
    print(json.dumps({"jsonrpc": "2.0", "id": request, "method": method, "params": params}), file=stdin, flush=True)


def _reply(lines: Iterator[str], request: int, update: Callable[[dict], None] | None = None) -> dict:
    for line in lines:
        event = json.loads(line)
        if "error" in event:
            _failure(event)
        if "method" in event:
            if "id" in event or event["method"] != "session/update" or update is None:
                raise ValueError("Unexpected Antigravity request or notification")
            update(event["params"])
        else:
            if event["id"] != request or not isinstance(event["result"], dict):
                raise ValueError("Unexpected Antigravity reply")
            result: dict = event["result"]
            return result
    raise RuntimeError("Antigravity exited before completing the assignment")


def converse(stdin: IO[str], lines: Iterator[str], route: AntigravityRoute, prompt: str, game: Game | None) -> str:
    """One ACP prompt. Only the editor-facing message and thought chunks supply replay text."""
    _rpc(stdin, 1, "initialize", protocolVersion=1, clientCapabilities={})
    if _reply(lines, 1)["protocolVersion"] != 1:
        raise RuntimeError("Expected ACP v1")
    _rpc(stdin, 2, "session/new", cwd=_HOME + "/game", mcpServers=[])
    start = _reply(lines, 2)
    session = start["sessionId"]
    if not session or route.model_id not in {m["modelId"] for m in start["models"]["availableModels"]}:
        raise ValueError("Requested Antigravity model is unavailable")

    pending: tuple[str, dict] | None = None
    seen: set[str] = set()
    messages: list[str] = []
    thoughts: list[str] = []

    def emit(kind: str, native: dict, **public: object) -> int:
        assert game is not None
        return game.capture(
            json.dumps(
                {
                    "type": kind,
                    "session_id": session,
                    "turn_id": "1",
                    "ts": datetime.now(UTC).isoformat(),
                    "native": native,
                    "public": public,
                }
            )
        )

    def response(boundary: dict, **fields: object) -> int:
        for parts, name in ((messages, "assistant_text"), (thoughts, "reasoning_summary")):
            text = "".join(parts)
            if text.strip():
                fields[name] = text
        seq = emit("llm_response", {"boundary": boundary, "messages": messages, "summaries": thoughts}, **fields)
        messages.clear()
        thoughts.clear()
        return seq

    def update(params: dict) -> None:
        nonlocal pending
        if params["sessionId"] != session:
            raise ValueError("Unexpected Antigravity conversation")
        u = params["update"]
        kind = u["sessionUpdate"]
        if kind == "config_option_update":
            selected = {o["id"]: o["currentValue"] for o in u["configOptions"]}
            if selected["model"] + "-" + selected["thought_level"] != route.model_id:
                raise ValueError("Unexpected Antigravity model change")
        elif kind in ("agent_message_chunk", "agent_thought_chunk"):
            if u["content"]["type"] != "text":
                raise ValueError("Expected Antigravity text")
            parts = messages if kind == "agent_message_chunk" else thoughts
            parts.append(u["content"]["text"])
        elif kind in ("tool_call", "tool_call_update"):
            if game is None or u["name"] != "call_mcp_tool":
                raise ValueError("Unexpected Antigravity tool")
            call_id = u["toolCallId"]
            tool = u["rawInput"]
            if kind == "tool_call":
                if pending is not None or call_id in seen or u["status"] != "in_progress":
                    raise ValueError("Overlapping or duplicate Antigravity call")
                pending = (call_id, tool)
                seen.add(call_id)
                seq = response({"toolCallId": call_id, "rawInput": tool})
                game.dispatch(seq, session, call_id, tool)
            else:
                if pending != (call_id, tool) or u["status"] != "completed":
                    raise ValueError("Unmatched or failed Antigravity call")
                emit("tool", {"toolCallId": call_id, "rawInput": tool, "rawOutput": u["rawOutput"]})
                pending = None
        elif kind not in ("available_commands_update", "usage_update", "session_info_update"):
            raise ValueError("Unexpected Antigravity session event")

    _rpc(stdin, 3, "session/set_model", sessionId=session, modelId=route.model_id)
    _reply(lines, 3, update)
    _rpc(stdin, 4, "session/prompt", sessionId=session, prompt=[{"type": "text", "text": prompt}])
    result = _reply(lines, 4, update)
    if result["stopReason"] != "end_turn" or pending is not None or (game is not None and not game.finished):
        raise RuntimeError("Antigravity stopped before completing the assignment")
    final = "".join(messages)
    if not final.strip():
        raise RuntimeError("Antigravity returned no final message")
    if game is not None:
        # ACP usage_update describes context occupancy, not per-response billing.
        response(result, usage=_usage(result["usage"]))
    return final


def execute(
    route: AntigravityRoute, prompt: str, *, tools: list[str] | None = None, capture: Callable[[str], int] | None = None
) -> str:
    if (tools is None) != (capture is None):
        raise ValueError("Antigravity needs a traced seat or a read-only task")
    box = _sandbox()
    version = subprocess.check_output([*box, "/agy", "--version"], env=_ENV, text=True, timeout=15)
    if version.strip() != AGY_VERSION:
        raise ValueError(f"Expected agy {AGY_VERSION}")
    if subprocess.run([*box, "/agy", "login", "--status"], env=_ENV, capture_output=True, timeout=15).returncode:
        raise RuntimeError("Run agy login on the host before using Antigravity")
    with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links:
        work = Path(directory)
        env = _ENV.copy()
        game = None
        if tools is not None and capture is not None:
            link = work / "link"
            link.mkdir()
            links.bind(str(link / "runner.sock"))
            links.settimeout(10)
            game = Game(tools, capture, links, link)
            env[SEAT_ENDPOINT] = os.environ[SEAT_ENDPOINT]
        settings = work / "settings.json"
        settings.write_text(_settings(tools))
        command = [
            *box,
            *_agent(work, tools),
            "--ro-bind",
            str(settings),
            _HOME + "/.gemini/antigravity-cli/settings.json",
            "/agy",
            "acp",
            "--agent",
            "magebench",
            "--sandbox",
        ]
        with subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        ) as proc:
            assert proc.stdout and proc.stdin
            try:
                lines = iter(proc.stdout) if game is None else seat_events(proc.stdout.fileno(), links)
                result = converse(proc.stdin, lines, route, prompt, game)
                proc.stdin.close()
                if proc.wait(timeout=15):
                    raise RuntimeError("Antigravity exited with an error")
                return result
            finally:
                if proc.poll() is None:
                    proc.terminate()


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
    route = AntigravityRoute(args.route, args.model, args.effort)
    with external_trace(args.game_dir, args.username, (os.environ[SEAT_ENDPOINT],)) as capture:
        try:
            execute(route, args.objective, tools=args.tools, capture=capture)
        except SeatRevokedError:
            return


if __name__ == "__main__":
    main()
