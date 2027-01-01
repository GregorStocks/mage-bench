"""Run the pinned Codex CLI with the host's ChatGPT login or an explicit Responses provider."""

import argparse
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from magebench.common.llm_cost import llm_base_url
from magebench.game.agent_trace import external_trace
from magebench.game.competitors import Inference
from magebench.pilot import codex_app
from magebench.pilot.bridge_transport import SEAT_ENDPOINT

CODEX_VERSION = "0.180.0"
_CLI = str(Path(__file__).resolve().parents[3] / "agents/codex/node_modules/.bin/codex")
_MODELS = {
    "chatgpt": (
        "openai/gpt-6.3-astra",
        "openai/gpt-6.1-sol",
        "openai/gpt-5.5",
    ),
    "openrouter": ("openai/gpt-5.5",),
}
_EFFORTS = ("low", "medium", "high")


@dataclass(frozen=True)
class CodexRoute:
    name: str
    model: str
    effort: str

    def __post_init__(self) -> None:
        efforts = (*_EFFORTS, "xhigh") if self.name == "chatgpt" else _EFFORTS
        if self.name not in _MODELS or self.model not in _MODELS[self.name] or self.effort not in efforts:
            raise ValueError(f"Expected chatgpt or openrouter with a supported model {_MODELS} and effort in {efforts}")

    @property
    def model_id(self) -> str:
        return self.model.removeprefix("openai/") if self.name == "chatgpt" else self.model

    @property
    def inference(self) -> Inference:
        if self.name == "chatgpt":
            return Inference(provider="openai", billing="subscription")
        return Inference.api("openrouter", None)


def _router_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key or not key.strip():
        raise ValueError("OpenRouter requires OPENROUTER_API_KEY")
    return key


def _model_catalog(route: CodexRoute, work: Path, env: dict[str, str]) -> tuple[str, Path]:
    # Load only the pinned binary's offline catalog, before attaching credentials.
    bundled = subprocess.check_output(
        [_CLI, "debug", "models", "--bundled"], cwd=work, env=env, text=True, timeout=10, stderr=subprocess.PIPE
    )
    slug = route.model.removeprefix("openai/")
    matches = [m for m in json.loads(bundled)["models"] if m["slug"] == slug]
    if len(matches) != 1 or route.effort not in {level["effort"] for level in matches[0]["supported_reasoning_levels"]}:
        raise ValueError(f"Codex requires bundled model metadata for {slug} with {route.effort} effort")
    # OpenRouter requires the qualified ID. Expose the game tools directly,
    # without deferred tool search or a filesystem patch tool on either route.
    model = route.model_id
    entry = {
        **matches[0],
        "slug": model,
        "apply_patch_tool_type": None,
        "supports_search_tool": False,
        "tool_mode": None,
        "node_repl_disabled": True,
    }
    path = work / "catalog.json"
    path.write_text(json.dumps({"models": [entry]}))
    return model, path


def command(route: CodexRoute, work: Path, tools: list[str] | None) -> tuple[list[str], dict[str, str]]:
    # Neither the invoking shell's providers nor the user's MCP servers, plugins,
    # repository instructions, proxy settings or other account may follow this run.
    env = {"PATH": os.environ["PATH"], "HOME": str(work), "CODEX_HOME": str(work)}
    version = subprocess.check_output(
        [_CLI, "--version"], cwd=work, env=env, text=True, timeout=10, stderr=subprocess.PIPE
    )
    if version.strip() != f"codex-cli {CODEX_VERSION}":
        raise ValueError(f"Expected codex-cli {CODEX_VERSION}")
    model, catalog = _model_catalog(route, work, env)
    if tools is None:
        args = [
            _CLI,
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "--sandbox",
            "read-only",
            "--web-search",
            "disabled",
            "--no-subagents",
            "--no-read-memories",
            "--model",
            model,
            "--effort",
            route.effort,
            "--reasoning-summary",
            "detailed" if route.name == "chatgpt" else "auto",
        ]
    else:
        args = [_CLI, "app-server", "--stdio", "-c", 'web_search="disabled"', "--disable", "memories"]
    args.extend(
        [
            "-c",
            f"model_catalog_json={json.dumps(str(catalog))}",
            "-c",
            'approval_policy="never"',
            "-c",
            'shell_environment_policy.inherit="none"',
            "-c",
            "analytics.enabled=false",
            "-c",
            "project_doc_max_bytes=0",
            "--enable",
            "skip_host_skill_discovery",
            "-c",
            "suppress_unstable_features_warning=true",
        ]
    )
    for feature in (
        "shell_tool",
        "unified_exec",
        "shell_snapshot",
        "view_image",
        "image_generation",
        "plugins",
        "hooks",
        "skill_mcp_dependency_install",
        "apps",
        "goals",
        "multi_agent",
        "multi_agent_v2",
    ):
        args.extend(["--disable", feature])
    if route.name == "chatgpt":
        # Follow the CLI's login location while keeping HOME and cwd isolated.
        # An explicit CODEX_HOME selects exactly one account, even when logged out.
        home = Path.home() / ".codex"
        if "CODEX_HOME" in os.environ:
            home = Path(os.environ["CODEX_HOME"])
            if not home.is_absolute():
                raise ValueError("CODEX_HOME must be an absolute path")
        if tools is not None:
            # app-server lacks exec's --ignore-user-config. Expose only the file
            # login, never the host's MCP servers, plugins, skills or hooks.
            login = home / "auth.json"
            if not login.is_file():
                raise ValueError("Codex games require file-based ChatGPT sign-in on the host")
            (work / "auth.json").symlink_to(login)
        else:
            env["CODEX_HOME"] = str(home)
        status = subprocess.run(
            [_CLI, "login", "status"], cwd=work, env=env, capture_output=True, text=True, timeout=15
        )
        if status.returncode or "Logged in using ChatGPT" not in (status.stdout + status.stderr).splitlines():
            raise ValueError("Run codex login with ChatGPT on the host")
        args.extend(["-c", 'forced_login_method="chatgpt"'])
        # Avoid sequential_cutoff on short game actions.
        args.extend(["--disable", "concurrent_reasoning_summaries"])
    else:
        env["OPENROUTER_API_KEY"] = _router_key()
        provider = (
            'model_providers.openrouter={name="OpenRouter",wire_api="responses",'
            f'base_url="{llm_base_url("openrouter")}",env_key="OPENROUTER_API_KEY",'
            "supports_websockets=false,request_max_retries=0,stream_max_retries=0}"
        )
        args.extend(["-c", 'model_provider="openrouter"', "-c", provider])
    if tools is not None:
        if not tools or not {"pass_priority", "choose_action"}.issubset(tools):
            raise ValueError("Codex needs the game decision tools")
        env[SEAT_ENDPOINT] = os.environ[SEAT_ENDPOINT]
        adapter = Path(__file__).with_name("codex_mcp.py")
        args.extend(
            [
                "-c",
                (
                    f'mcp_servers.game={{command={json.dumps(sys.executable)},args=["-I",{json.dumps(str(adapter))}],'
                    f'env_vars=["{SEAT_ENDPOINT}"],enabled_tools={json.dumps(tools)},'
                    'required=true,default_tools_approval_mode="approve",tool_timeout_sec=86400}'
                ),
            ]
        )
    return args, env


def consume(
    events: Iterable[dict],
    tools: list[str] | None,
    capture: Callable[[str], int] | None,
    dispatch: Callable[[int, dict], None] | None = None,
) -> str:
    """A single Codex turn spans many MCP calls. Only the final event carries aggregate usage."""
    session = None
    started = completed = finished = False
    messages: list[dict] = []
    pending: dict[str, str] = {}

    def emit(kind: str, event: dict, **public: object) -> int | None:
        if capture is not None:
            return capture(
                json.dumps(
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "type": kind,
                        "session_id": session,
                        "turn_id": "1",
                        "native": event,
                        "public": public,
                    }
                )
            )

        return None

    def response(boundary: dict, **fields: object) -> int | None:
        for kind, name in (("reasoning", "reasoning_summary"), ("agent_message", "assistant_text")):
            parts = [item["text"] for item in messages if item["type"] == kind and item["text"].strip()]
            if parts:
                fields[name] = "\n".join(parts)
        seq = emit("llm_response", {"items": messages, "boundary": boundary}, **fields)
        messages.clear()
        return seq

    response_seq = None
    final = None
    for event in events:
        kind = event["type"]
        if kind in ("turn.failed", "error"):
            # Upstream errors can contain credentials and private transport details.
            if any(word in json.dumps(event).lower() for word in ("quota", "usage limit", "rate limit", "429")):
                raise RuntimeError("Codex quota or rate limit reached")
            raise RuntimeError("Codex inference failed")
        if kind == "thread.started" and session is None:
            session = event["thread_id"]
            continue
        if not session or completed:
            raise ValueError("Unexpected Codex thread lifecycle")
        if kind == "turn.started" and not started:
            started = True
            continue
        if kind == "item.completed" and event["item"]["type"] == "error":
            if event["item"]["message"].startswith("Model metadata for "):
                raise RuntimeError("Codex has no metadata for the selected model")
            raise RuntimeError("Codex reported an error or warning")
        if not started:
            raise ValueError("Missing Codex turn start")
        if kind == "turn.completed":
            usage = event["usage"]
            if not messages or messages[-1]["type"] != "agent_message":
                raise RuntimeError("Codex returned no final message")
            final = messages[-1]["text"]
            response(
                event,
                usage={
                    "prompt_tokens": usage["input_tokens"],
                    "cached_tokens": usage["cached_input_tokens"],
                    "completion_tokens": usage["output_tokens"],
                    "reasoning_tokens": usage["reasoning_output_tokens"],
                },
            )
            completed = True
            continue
        if kind not in ("item.started", "item.completed"):
            raise ValueError("Unexpected Codex event")
        item = event["item"]
        if item["type"] == "mcp_tool_call":
            if not tools or item["server"] != "game" or item["tool"] not in tools:
                raise ValueError("Unexpected Codex tool")
            if kind == "item.started":
                if finished or item["id"] in pending:
                    raise ValueError("Invalid Codex tool start")
                if not pending:
                    response_seq = response(event)
                if dispatch is not None:
                    assert response_seq is not None
                    dispatch(response_seq, item)
                pending[item["id"]] = item["tool"]
            else:
                if pending.pop(item["id"]) != item["tool"] or item["status"] != "completed" or item["error"]:
                    raise RuntimeError("Codex game tool failed")
                state = item["result"]["structured_content"]
                if state is not None:
                    finished = finished or state.get("game_over") is True or state.get("player_dead") is True
                # Java owns the replay's tool events. The native item stays in the private trace.
                emit("tool", event)
        elif item["type"] in ("reasoning", "agent_message"):
            if kind == "item.completed":
                messages.append(item)
        else:
            raise ValueError("Unexpected Codex item")
    if not completed or pending or (tools is not None and not finished):
        raise RuntimeError("Codex exited before completing the assignment")
    if not isinstance(final, str) or not final.strip():
        raise RuntimeError("Codex returned no final message")
    return final


class SeatRevokedError(Exception):
    """The service closed the seat while Codex was thinking."""


def _seat_events(stdout: int, links: socket.socket) -> Iterator[str]:
    # Read unbuffered chunks so a partial JSON line cannot hide revocation.
    buffer = bytearray()
    while True:
        ready, _, _ = select.select([stdout, links.fileno()], [], [])
        if links.fileno() in ready:
            status = int(links.recv(64))
            if status == 410:
                raise SeatRevokedError
            raise RuntimeError(f"Game service returned HTTP {status}")
        chunk = os.read(stdout, 65536)
        if not chunk:
            if buffer:
                raise ValueError("Truncated Codex event")
            return
        buffer.extend(chunk)
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            yield line.decode()


def execute(
    route: CodexRoute,
    prompt: str,
    *,
    tools: list[str] | None = None,
    capture: Callable[[str], int] | None = None,
    schema: dict | None = None,
    sessions: Path | None = None,
) -> str:
    if (tools is None) != (capture is None) or (tools is None) == (schema is None):
        raise ValueError("Codex needs either a traced game seat or a standalone analysis schema")
    with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links:
        work = Path(directory)
        args, env = command(route, work, tools)
        if tools is not None:
            assert sessions is not None
            sessions.mkdir(mode=0o700)
            (work / "sessions").symlink_to(sessions.resolve(), target_is_directory=True)
            links.bind(str(work / "runner.sock"))
            links.settimeout(10)

        def dispatch(seq: int, item: dict) -> None:
            # Codex emits item.started independently of its stdio MCP request.
            # Commit the response before Java can resolve even an instant call.
            link = json.dumps([seq, item["tool"], item["arguments"]]).encode()
            links.sendto(link, str(work / "game.sock"))

        if schema is not None:
            path = work / "schema.json"
            path.write_text(json.dumps(schema))
            args.extend(["--output-schema", str(path), "-"])
        with subprocess.Popen(
            args,
            env=env,
            cwd=work,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as process:
            assert process.stdin and process.stdout
            try:
                if tools is not None:
                    events = codex_app.play(
                        process.stdin,
                        _seat_events(process.stdout.fileno(), links),
                        work,
                        prompt,
                        route.model_id,
                        route.effort,
                        "openai" if route.name == "chatgpt" else "openrouter",
                    )
                    result = consume(events, tools, capture, dispatch)
                    process.stdin.close()
                else:
                    process.stdin.write(prompt)
                    process.stdin.close()
                    result = consume(map(json.loads, process.stdout), None, None)
                if process.wait(timeout=15) != 0:
                    raise RuntimeError(f"Codex failed with exit status {process.returncode}")
                return result
            finally:
                if process.poll() is None:
                    # The npm launcher forwards SIGTERM to the actual CLI.
                    process.terminate()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--route", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--objective", required=True)
    parser.add_argument("--tools", nargs="+", required=True)
    args = parser.parse_args()
    route = CodexRoute(args.route, args.model, args.effort)
    secrets: tuple[str, ...] = (os.environ[SEAT_ENDPOINT],)
    if route.name == "openrouter":
        secrets += (_router_key(),)
    with external_trace(args.game_dir, args.username, secrets) as capture:
        try:
            execute(
                route,
                args.objective,
                tools=args.tools,
                capture=capture,
                sessions=args.game_dir / f"{args.username}_sessions",
            )
        except SeatRevokedError:
            # As with the pilot, /await decides whether the game completed.
            return


if __name__ == "__main__":
    main()
