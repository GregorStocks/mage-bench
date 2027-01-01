"""One isolated Antigravity CLI conversation per game or read-only evaluation."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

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
        "prompt_tokens": raw["input_tokens"] + raw["cache_read_tokens"],
        "cached_tokens": raw["cache_read_tokens"],
        "completion_tokens": raw["output_tokens"],
        "reasoning_tokens": raw["thinking_tokens"],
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

    def dispatch(self, response: int, session: str, index: int, params: dict) -> None:
        tool = params["ToolName"]
        if params["ServerName"] != "game" or tool not in self.tools or self.finished:
            raise ValueError("Unexpected Antigravity MCP call")
        link = [response, tool, params["Arguments"], session, index]
        self.links.sendto(json.dumps(link).encode(), str(self.directory / "game.sock"))

    @property
    def finished(self) -> bool:
        return (self.directory / "finished").is_file()


def consume(lines: Iterable[str], route: AntigravityRoute, game: Game | None) -> str:
    session = None
    current = None
    completed_index = -1
    pending = None
    response = None
    result = None
    chunks: list[str] = []
    totals = dict.fromkeys(("prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens"), 0)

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

    for line in lines:
        event = json.loads(line)
        kind = event["event"]
        if result is not None:
            raise ValueError("Unexpected event after Antigravity result")
        if kind == "result" and event["result"]["status"] != "SUCCESS":
            _failure(event["result"])
        if kind == "init" and session is None:
            init = event["init"]
            if (
                init["model"] != route.model_id
                or init["agent"] != "magebench"
                or init["permission_mode"] != "request-review"
            ):
                raise ValueError("Unexpected Antigravity configuration")
            session = event["conversation_id"]
            continue
        if not session or kind not in ("step_update", "result") or event[kind]["conversation_id"] != session:
            raise ValueError("Unexpected Antigravity conversation")
        if kind == "result":
            result = event["result"]
            if current is not None or pending is not None or _usage(result["usage"]) != totals:
                raise ValueError("Incomplete Antigravity steps or usage")
            continue
        step = event["step_update"]
        index = step["step_index"]
        status = step["state"]
        if index <= completed_index:
            raise ValueError("Out-of-order Antigravity step")
        if status == "DONE":
            completed_index = index
        if status == "ERROR":
            _failure(step)
        if status not in ("ACTIVE", "DONE"):
            raise ValueError("Unexpected Antigravity step state")
        if step["step_type"] == "agent_response":
            if pending is not None or current not in (None, index):
                raise ValueError("Overlapping Antigravity responses")
            current = index
            if "text_delta" in step:
                chunks.append(step["text_delta"])
            if status == "DONE":
                usage = _usage(step["usage"])
                for key, value in usage.items():
                    totals[key] += value
                if game is not None:
                    text = "".join(chunks)
                    fields = {"assistant_text": text} if text.strip() else {}
                    response = emit(
                        "llm_response",
                        {"step_index": index, "text": text, "usage": step["usage"]},
                        usage=usage,
                        **fields,
                    )
                chunks.clear()
                current = None
        elif step["step_type"] == "tool":
            if game is None or step["tool_name"] != "call_mcp_tool" or current is not None or response is None:
                raise ValueError("Unexpected Antigravity tool")
            if "error" in step["tool_info"]:
                _failure(step["tool_info"]["error"])
            params = step["tool_info"]["parameters"]
            if status == "ACTIVE" and pending is None:
                game.dispatch(response, session, index, params)
                pending = (index, params)
            elif pending != (index, params):
                raise ValueError("Unmatched Antigravity tool step")
            if status == "DONE":
                emit("tool", {"step_index": index, "tool_info": step["tool_info"]})
                pending = None
        elif step["step_type"] not in ("checkpoint", "user_input"):
            raise ValueError("Unexpected Antigravity step")
    if result is None or (game is not None and not game.finished):
        raise RuntimeError("Antigravity exited before completing the assignment")
    final = result["response"]
    if not isinstance(final, str) or not final.strip():
        raise RuntimeError("Antigravity returned no final message")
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
        command = [
            *box,
            *_agent(work, tools),
            "/agy",
            "--no-server",
            "--agent",
            "magebench",
            "--sandbox",
            "--disable-slash-commands",
            "--settings",
            _settings(tools),
            "--model",
            route.model_id,
            "--output-format",
            "stream-json",
            "--input-format",
            "stream-json",
        ]
        with subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        ) as proc:
            assert proc.stdout and proc.stdin
            try:
                print(json.dumps({"event": "user", "message": {"content": prompt}}), file=proc.stdin)
                proc.stdin.close()
                stream = proc.stdout if game is None else seat_events(proc.stdout.fileno(), links)
                result = consume(stream, route, game)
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
