"""Shared helpers for golden prompt integration tests.

Runs real XMage games, captures the exact production prompt messages that
``run_pilot_loop()`` would send to the LLM, and compares against golden files.

These are integration tests that require compilation and a running XMage server.
They are NOT included in ``make test`` — run them with ``make test-golden``.

To run:    make test-golden
To update: make regen-golden
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import os
import time
import urllib.error
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import psutil
from mcp.types import CallToolResult

from magebench.analysis.blunder.blunder_analysis import build_decision_prompt
from magebench.analysis.blunder.blunder_context import (
    actions_by_turn,
    collect_card_names,
    game_overview,
    get_oracle_texts,
)
from magebench.analysis.blunder.blunder_eval_common import decision_index
from magebench.analysis.blunder.extract_decisions import extract_decisions
from magebench.common.json5_utils import dumps_json5, loads_json5
from magebench.game.export_game import build_export
from magebench.game.game_export_types import BuiltGameExport, Decision, json_default
from magebench.game.game_log import GameLogWriter
from magebench.game.harness_epoch import HARNESS_EPOCH
from magebench.orchestration.game_service import Game, GameService
from magebench.pilot.pilot import DEFAULT_MODEL, run_pilot_loop
from magebench.pilot.pilot_bridge import ToolResult, mcp_tools_to_openai
from magebench.pilot.prompts import load_prompts
from magebench.pilot.replay import (
    _is_meta_script_step,
    _run_meta_script_step,
    execute_replay_script,
)
from tests.golden_test_identities import GoldenTestIdentity

# ---------------------------------------------------------------------------
# Timing instrumentation
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class PhaseTiming:
    """A single recorded phase timing."""

    test_name: str
    phase: str
    duration: float


_all_timings: list[PhaseTiming] = []


@dataclasses.dataclass
class RssSnapshot:
    """A single recorded process-tree RSS snapshot."""

    label: str
    total_rss_bytes: int
    process_rss_bytes: dict[str, int]


_rss_snapshots: list[RssSnapshot] = []


@contextmanager
def timed_phase(test_name: str, phase: str) -> Generator[None, None, None]:
    """Record wall-clock time for a named phase and print it in real-time."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        duration = time.monotonic() - t0
        _all_timings.append(PhaseTiming(test_name, phase, duration))
        print(f"  [{test_name}/{phase}] {duration:.1f}s", flush=True)


def get_all_timings() -> list[PhaseTiming]:
    """Return all recorded timings (for testing)."""
    return list(_all_timings)


def clear_timings() -> None:
    """Clear all recorded timings (for testing)."""
    _all_timings.clear()


def get_rss_snapshots() -> list[RssSnapshot]:
    """Return all recorded RSS snapshots (for testing)."""
    return list(_rss_snapshots)


def clear_rss_snapshots() -> None:
    """Clear all recorded RSS snapshots (for testing)."""
    _rss_snapshots.clear()


def collect_worker_measurements(timings: list[dict], snapshots: list[dict]) -> None:
    """Include each worker's cases in the controller's service-wide summary."""
    _all_timings.extend(PhaseTiming(**item) for item in timings)
    _rss_snapshots.extend(RssSnapshot(**item) for item in snapshots)


def _format_rss_bytes(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def _process_tree_rss_bytes(pid: int) -> int:
    """Return RSS for a process and all live descendants."""
    try:
        root = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0

    total = 0
    for proc in [root, *root.children(recursive=True)]:
        try:
            total += proc.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


def record_rss_snapshot(label: str, processes: Mapping[str, int]) -> None:
    """Capture and print process-tree RSS for the given processes."""
    if not processes:
        return

    process_rss_bytes: dict[str, int] = {}
    total_rss_bytes = 0
    for process_label, pid in processes.items():
        rss_bytes = _process_tree_rss_bytes(pid)
        process_rss_bytes[process_label] = rss_bytes
        total_rss_bytes += rss_bytes

    _rss_snapshots.append(RssSnapshot(label, total_rss_bytes, process_rss_bytes))
    breakdown = " ".join(
        f"{process_label}:{_format_rss_bytes(rss_bytes)}" for process_label, rss_bytes in process_rss_bytes.items()
    )
    print(
        f"  [rss/{label}] total={_format_rss_bytes(total_rss_bytes)} [{breakdown}] pids={dict(processes)}",
        flush=True,
    )


def print_timing_summary() -> None:
    """Print an aggregate timing summary of all recorded phases."""
    if not _all_timings:
        return

    print("\n=== Golden Test Timing Summary ===\n", flush=True)

    # Session setup vs per-test
    session_timings = [t for t in _all_timings if t.test_name == "session"]
    test_timings = [t for t in _all_timings if t.test_name != "session"]

    # Session setup
    if session_timings:
        print("Session setup:", flush=True)
        setup_total = 0.0
        for t in session_timings:
            print(f"  {t.phase:<28s} {t.duration:>6.1f}s", flush=True)
            setup_total += t.duration
        print(f"  {'setup total':<28s} {setup_total:>6.1f}s", flush=True)
        print(flush=True)

    # Per-test breakdown
    if test_timings:
        # Group by test name, preserving order
        tests_seen: list[str] = []
        by_test: dict[str, list[PhaseTiming]] = defaultdict(list)
        for t in test_timings:
            if t.test_name not in tests_seen:
                tests_seen.append(t.test_name)
            by_test[t.test_name].append(t)

        print("Per-test breakdown:", flush=True)
        for test_name in tests_seen:
            phases = by_test[test_name]
            test_total = sum(p.duration for p in phases)
            phase_strs = [f"{p.phase}:{p.duration:.1f}" for p in phases]
            print(
                f"  {test_name:<32s} {test_total:>6.1f}s  [{' '.join(phase_strs)}]",
                flush=True,
            )
        print(flush=True)

    # Aggregate
    total = sum(t.duration for t in _all_timings)
    minutes = int(total // 60)
    seconds = total % 60
    print(f"Aggregate ({minutes}m {seconds:.1f}s total):", flush=True)

    # Sum by phase across all tests
    by_phase: dict[str, float] = defaultdict(float)
    for t in _all_timings:
        by_phase[t.phase] += t.duration
    for phase, duration in sorted(by_phase.items(), key=lambda x: -x[1]):
        pct = (duration / total * 100) if total > 0 else 0
        print(f"  {phase:<28s} {duration:>6.1f}s  ({pct:>4.1f}%)", flush=True)
    print(flush=True)


def print_rss_summary() -> None:
    """Print all recorded RSS snapshots and the peak total RSS."""
    if not _rss_snapshots:
        return

    print("\n=== Golden Test RSS Summary ===\n", flush=True)
    peak_snapshot = max(_rss_snapshots, key=lambda snapshot: snapshot.total_rss_bytes)
    print(
        f"Peak sampled RSS: {_format_rss_bytes(peak_snapshot.total_rss_bytes)} at {peak_snapshot.label}",
        flush=True,
    )
    print("Snapshots:", flush=True)
    for snapshot in _rss_snapshots:
        breakdown = " ".join(
            f"{process_label}:{_format_rss_bytes(rss_bytes)}"
            for process_label, rss_bytes in snapshot.process_rss_bytes.items()
        )
        print(
            f"  {snapshot.label:<32s} {_format_rss_bytes(snapshot.total_rss_bytes):>10s}  [{breakdown}]",
            flush=True,
        )
    print(flush=True)


TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
GOLDEN_DIR = TESTS_DIR / "golden" / "prompts"
GOLDEN_EXPORTS_DIR = TESTS_DIR / "golden" / "exports"
GOLDEN_BLUNDER_DIR = TESTS_DIR / "golden" / "blunder_prompts"

UPDATE_MODE = os.environ.get("UPDATE_GOLDEN", "").lower() in ("1", "true", "yes")
# Must stay above BridgeCallbackHandler.KEEPALIVE_CONCEDE_WAIT_SECONDS so
# cleanup doesn't time out while Java is still waiting for GAME_OVER.
CONCEDE_TIMEOUT_SECONDS = 20

# Default decks for tests (relative to project root)
DECK_RED_STOMPY = "Mage.Client/release/sample-decks/Legacy/Red-Stompy.dck"
DECK_GOBLINS = "Mage.Client/release/sample-decks/Legacy/Goblins.dck"

# Custom test decks (relative to project root)
DECK_BOLT_AND_BURN = "tests/decks/bolt_and_burn.dck"
DECK_BLACK_LOTUS_DIVINATION = "tests/decks/black_lotus_divination.dck"
DECK_CLONE_AND_MEMNITE = "tests/decks/clone_and_memnite.dck"
DECK_DARK_DEPTHS_COMBO = "tests/decks/dark_depths_combo.dck"
DECK_EMANCIPATION_ANGEL = "tests/decks/emancipation_angel.dck"
DECK_FILLER = "tests/decks/filler_opponent.dck"
DECK_MANA_DRAIN_FOF = "tests/decks/mana_drain_fact_or_fiction.dck"
DECK_PLAINS_LIONS = "tests/decks/plains_lions_opponent.dck"
DECK_SAVANNAH_LIONS = "tests/decks/savannah_lions.dck"
DECK_ANCIENT_STIRRINGS = "tests/decks/ancient_stirrings.dck"
DECK_MDFC_LAND_AND_SUSPEND = "tests/decks/mdfc_land_and_suspend.dck"
DECK_GRIZZLY_BEARS = "tests/decks/grizzly_bears.dck"
DECK_TWO_LIONS = "tests/decks/two_savannah_lions.dck"


class BridgeSession:
    """JSON-RPC client for one game-scoped player endpoint."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._ids = itertools.count(1)

    def _rpc(self, method: str, params: dict | None = None, timeout: int = 120) -> dict:
        request_id = next(self._ids)
        req: dict = {"jsonrpc": "2.0", "method": method, "id": request_id}
        if params is not None:
            req["params"] = params
        body = json.dumps(req, separators=(",", ":")).encode("utf-8")
        tool_name = (params or {}).get("name", "") if method == "tools/call" else ""
        rpc_label = f"{method}({tool_name})" if tool_name else method
        t0 = time.monotonic()
        print(f"[RPC #{request_id}] -> {rpc_label}", flush=True)
        http_req = urllib.request.Request(
            self._url,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(http_req, timeout=timeout) as http_resp:
                resp = json.loads(http_resp.read())
        except urllib.error.URLError as e:
            elapsed = time.monotonic() - t0
            msg = f"Bridge RPC error after {elapsed:.1f}s for {rpc_label}: {e}"
            print(f"[RPC #{request_id}] ERROR: {msg}", flush=True)
            raise RuntimeError(msg) from e
        elapsed = time.monotonic() - t0
        if elapsed > 5:
            print(f"[RPC #{request_id}] <- {rpc_label} OK ({elapsed:.1f}s)", flush=True)
        if "error" in resp and resp["error"] is not None:
            raise RuntimeError(f"MCP error: {resp['error']}")
        return resp["result"]

    def list_tool_defs(self) -> list[dict]:
        """Return raw MCP tool definitions."""
        result = self._rpc("tools/list", {})
        return result["tools"]

    def call_tool(
        self, name: str, arguments: dict | None = None, timeout: int | None = None, *, meta: dict | None = None
    ) -> CallToolResult:
        """Use the same MCP result model as the SDK connected to a live seat."""
        kwargs: dict = {"name": name, "arguments": arguments or {}}
        if meta is not None:
            kwargs["_meta"] = meta
        rpc_kwargs: dict = {}
        if timeout is not None:
            rpc_kwargs["timeout"] = timeout
        result = self._rpc("tools/call", kwargs, **rpc_kwargs)
        return CallToolResult.model_validate(result)

    def execute_tool(
        self, name: str, arguments: dict | None = None, *, timeout: int | None = None, meta: dict | None = None
    ) -> ToolResult:
        """Run the same result checks as the live pilot on synchronous scripts."""
        return ToolResult.from_mcp(name, self.call_tool(name, arguments, timeout, meta=meta))


def assert_seat_log(path: Path, game: Game) -> None:
    """A warm client must write exactly this game's opening and closing callbacks."""
    events = (json.loads(line) for line in path.read_text().splitlines())
    lifecycle = [(e["method"], e["gameId"]) for e in events if e["method"] in ("START_GAME", "GAME_OVER")]
    assert lifecycle == [("START_GAME", game.xmage_game_id), ("GAME_OVER", game.xmage_game_id)], path


def _assert_released_game(game_dir: Path, game: Game) -> list[dict]:
    events = assert_observer_log(game_dir)
    for i in range(len(game.seats)):
        assert_seat_log(game_dir / f"seat-{i}.jsonl", game)
        path = game_dir / f"seat-{i}-final.json"
        assert json.loads(path.read_text())["state"]["game_seq"] == events[-1]["game_seq"], path
    return events


def assert_observer_log(game_dir: Path) -> list[dict]:
    """Check the operator view independently of the server log used for exports."""
    events = [json.loads(line) for line in (game_dir / "game_events.jsonl").read_text().splitlines()]
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    game_seqs = [event["game_seq"] for event in events if "game_seq" in event]
    assert game_seqs == sorted(game_seqs)
    assert [event["type"] for event in events].count("game_over") == 1
    assert events[-1]["type"] == "game_over"
    final_view = next(event for event in reversed(events) if event["type"] == "state_snapshot")
    assert events[-1]["game_seq"] == final_view["game_seq"]

    server_end = json.loads((game_dir / "server_game_events.jsonl").read_text().splitlines()[-1])
    assert server_end["type"] == "game_end"
    if server_end["winner"] is None:
        assert events[-1]["message"] == "Game is a draw"
    else:
        assert server_end["winner"] in events[-1]["message"]
    assert server_end["life_totals"] == {p["name"]: p["life"] for p in final_view["players"]}
    # Stack objects have shared IDs, even when the two logs describe a trigger differently.
    observed_stack = [obj["id"] for obj in final_view["stack"]]
    expected_stack = [obj["id"] for obj in server_end["state"]["stack"]]
    assert observed_stack == expected_stack, f"Final stack differs (observer={observed_stack}, server={expected_stack})"

    # The server and observer can assign different IDs to interchangeable
    # copies of a card. Compare each seat's zones, preserving multiplicity.
    def zones(player: dict) -> dict[str, list]:
        return {
            "hand": sorted(card["name"] for card in player["hand"]),
            "graveyard": sorted(card["name"] for card in player["graveyard"]),
            "battlefield": sorted((card["name"], card["tapped"]) for card in player["battlefield"]),
        }

    authoritative = {p["name"]: p for p in server_end["state"]["players"]}
    for player in final_view["players"]:
        expected = authoritative[player["name"]]
        assert player["library_count"] == expected["library_size"], (
            f"{player['name']} final library differs "
            f"(observer={player['library_count']}, server={expected['library_size']})"
        )
        observed_zones, expected_zones = zones(player), zones(expected)
        assert observed_zones == expected_zones, (
            f"{player['name']} final zones differ (observer={observed_zones}, server={expected_zones})"
        )
    return events


def _run_scripted_opponent(bridge: BridgeSession, script: list[dict]) -> None:
    """Replay only the opponent's decisions. The scenario owns logs and concession."""

    async def call_tool(name: str, arguments: dict) -> ToolResult:
        result = bridge.execute_tool(name, arguments)
        data = result.data
        if data.get("success") is False or "error" in data or "error_code" in data:
            raise AssertionError(f"Scripted opponent {name}({arguments!r}) failed: {data!r}")
        return result

    prompts = load_prompts(REPO_ROOT / "puppeteer" / "prompts.json")
    asyncio.run(execute_replay_script(call_tool, script, prompts["default"], skip_postscript=True))


@dataclasses.dataclass(frozen=True)
class _MCPToolDef:
    name: str
    description: str
    input_schema: dict | None


def _pilot_script_from_replay_script(script: list[dict]) -> list[dict]:
    """Translate replay-harness scripts into production pilot LLM turns.

    The replay harness scripts start with ``pass_priority`` to obtain the
    opening decision. The real pilot does that internally in
    ``_prefetch_first_action()``, so prompt goldens must drop that first
    scripted step to match production history exactly.
    """
    assert script, "Golden pilot script must contain at least the initial pass_priority"
    first = script[0]
    assert first.get("name") == "pass_priority", (
        "Golden pilot scripts must start with pass_priority so production prefetch can consume the opening decision."
    )
    assert first.get("arguments", {}) == {}, (
        "Golden pilot scripts must start with pass_priority({}) because the real "
        "pilot prefetch does not send arguments."
    )
    # The scripted client validates assert_action against the preceding
    # result, including the prefetch, without issuing an extra tool call.
    return script[1:]


def _build_openai_tools_for_pilot(bridge: BridgeSession) -> list[dict]:
    """Build the production OpenAI tool list from the bridge's MCP tool defs."""
    tool_defs = [
        _MCPToolDef(
            name=tool["name"],
            description=tool.get("description", ""),
            input_schema=tool.get("inputSchema"),
        )
        for tool in bridge.list_tool_defs()
    ]
    return mcp_tools_to_openai(tool_defs)


class _AsyncBridgeSession:
    """Async adapter for the sync HTTP bridge wrapper used by golden tests."""

    def __init__(
        self,
        bridge: BridgeSession,
        execution_state: _ScriptedExecutionState | None = None,
    ) -> None:
        self._bridge = bridge
        self._execution_state = execution_state

    async def call_tool(self, name: str, arguments: dict, *, meta: dict | None = None) -> CallToolResult:
        result = self._bridge.call_tool(name, arguments, meta=meta)
        if self._execution_state is not None:
            self._execution_state.last_tool_name = name
            self._execution_state.last_result = result.structured_content
        return result


@dataclasses.dataclass(frozen=True)
class _ScriptedFunctionCall:
    name: str
    arguments: str


@dataclasses.dataclass(frozen=True)
class _ScriptedToolCall:
    id: str
    function: _ScriptedFunctionCall


@dataclasses.dataclass(frozen=True)
class _ScriptedMessage:
    content: str | None
    tool_calls: list[_ScriptedToolCall]


@dataclasses.dataclass(frozen=True)
class _ScriptedChoice:
    finish_reason: str
    message: _ScriptedMessage


class _ScriptedResponse:
    def __init__(self, step: dict, call_index: int) -> None:
        tool_call = _ScriptedToolCall(
            id=f"call_{call_index}",
            function=_ScriptedFunctionCall(
                name=step["name"],
                arguments=json.dumps(step.get("arguments", {})),
            ),
        )
        self.choices = [_ScriptedChoice(finish_reason="tool_calls", message=_ScriptedMessage(None, [tool_call]))]
        self.usage = None

    def model_dump(self) -> dict:
        choice = self.choices[0]
        tool_call = choice.message.tool_calls[0]
        return {
            "choices": [
                {
                    "finish_reason": choice.finish_reason,
                    "message": {
                        "content": choice.message.content,
                        "tool_calls": [
                            {
                                "id": tool_call.id,
                                "function": {
                                    "name": tool_call.function.name,
                                    "arguments": tool_call.function.arguments,
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": None,
        }


@dataclasses.dataclass
class _CapturedPilotRequest:
    last_messages: list[dict] | None = None
    post_script_messages: list[dict] | None = None


@dataclasses.dataclass
class _ScriptedExecutionState:
    last_tool_name: str | None = None
    last_result: dict | None = None


class _ScriptedChatCompletions:
    def __init__(
        self,
        script: list[dict],
        capture: _CapturedPilotRequest,
        execution_state: _ScriptedExecutionState | None = None,
    ) -> None:
        self._script = script
        self._capture = capture
        self._execution_state = execution_state
        self._step_index = 0
        self._call_index = 0

    async def create(self, **kwargs) -> _ScriptedResponse:
        self._capture.last_messages = json.loads(json.dumps(kwargs["messages"]))
        while self._step_index < len(self._script) and _is_meta_script_step(self._script[self._step_index]):
            _run_meta_script_step(
                self._script[self._step_index],
                last_tool_name=self._execution_state.last_tool_name if self._execution_state else None,
                last_result=self._execution_state.last_result if self._execution_state else None,
            )
            self._step_index += 1
        if self._step_index >= len(self._script):
            self._capture.post_script_messages = self._capture.last_messages
            raise asyncio.CancelledError()
        self._call_index += 1
        response = _ScriptedResponse(self._script[self._step_index], self._call_index)
        self._step_index += 1
        return response


class _ScriptedOpenAIClient:
    def __init__(
        self,
        script: list[dict],
        capture: _CapturedPilotRequest,
        execution_state: _ScriptedExecutionState | None = None,
    ) -> None:
        self.chat = SimpleNamespace(completions=_ScriptedChatCompletions(script, capture, execution_state))


def _run_pilot_on_bridge(
    bridge: BridgeSession,
    script: list[dict],
    game_dir: Path,
    player_name: str,
    deck_path: str,
) -> list[dict]:
    """Run the real pilot loop with a scripted fake client and capture the prompt."""
    config_anchor = REPO_ROOT / "puppeteer" / "prompts.json"
    prompts = load_prompts(config_anchor)
    assert "default" in prompts, "prompts.json must contain a 'default' key"
    system_prompt = prompts["default"]

    openai_tools = _build_openai_tools_for_pilot(bridge)
    tool_names = [tool["function"]["name"] for tool in openai_tools]
    pilot_script = _pilot_script_from_replay_script(script)
    capture = _CapturedPilotRequest()
    execution_state = _ScriptedExecutionState()
    client = _ScriptedOpenAIClient(pilot_script, capture, execution_state)
    session = _AsyncBridgeSession(bridge, execution_state)

    with GameLogWriter(game_dir, player_name) as game_log:
        game_log.emit(
            "game_start",
            model=DEFAULT_MODEL,
            system_prompt=system_prompt,
            available_tools=tool_names,
            deck_path=str(REPO_ROOT / deck_path),
        )
        try:
            asyncio.run(
                run_pilot_loop(
                    session=session,
                    client=client,
                    model=DEFAULT_MODEL,
                    system_prompt=system_prompt,
                    tools=openai_tools,
                    prices={},
                    username=player_name,
                    game_dir=game_dir,
                    game_log=game_log,
                )
            )
        except asyncio.CancelledError:
            # Only the scripted client reaching its final request is expected.
            if capture.post_script_messages is None:
                raise
        finally:
            game_log.emit("game_end", total_cost_usd=round(game_log.last_cumulative_cost_usd(), 6))

    # The scripted client stops at a decision. Concede only in that case.
    # Natural game end already revoked the player endpoint.
    if capture.post_script_messages is not None:
        response = bridge.execute_tool("concede", timeout=CONCEDE_TIMEOUT_SECONDS)
        if not response.data["success"]:
            raise RuntimeError(f"{player_name} did not confirm game end")

    prompt = capture.last_messages
    assert prompt is not None, "Scripted pilot did not capture a prompt"
    prompt_path = game_dir / f"{player_name}_golden_prompt.json"
    prompt_path.write_text(json.dumps(prompt, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return prompt


def _is_game_over(data: dict) -> bool:
    return bool(data.get("game_over") or data.get("player_dead") or data.get("stop_reason") == "game_over")


def _run_opponent_autopass(bridge: BridgeSession) -> dict:
    """Auto-pass for the opponent until the game ends.

    Uses ``pass_priority(until=end_of_turn)`` to batch-handle callbacks
    inside Java without per-callback HTTP round-trips. ``until=end_of_turn``
    now clears when the turn advances, so the harness must explicitly decline
    ``playable_cards`` prompts on the next turn.

    Falls back to ``choose_action`` only for the callbacks that
    ``pass_priority`` cannot handle automatically (combat declarations,
    GAME_CHOOSE_ABILITY, GAME_CHOOSE_CHOICE, or a playable-cards prompt that
    the autopass opponent should decline).
    """
    while True:
        data = bridge.execute_tool("pass_priority", {"until": "end_of_turn"}).data
        if _is_game_over(data):
            return data
        stop_reason = data.get("stop_reason")
        if stop_reason in ("non_priority_action", "combat", "playable_cards"):
            # pass_priority can't auto-handle these; use choose_action.
            data = bridge.execute_tool("choose_action", {"choice": "no"}).data
            if _is_game_over(data):
                return data
            # Prompts that don't accept "no" (GAME_CHOOSE_ABILITY,
            # GAME_CHOOSE_CHOICE) need an index — select the first option.
            if not data.get("success") and data.get("retryable"):
                data = bridge.execute_tool("choose_action", {"choice": "0"}).data
                if _is_game_over(data):
                    return data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class GoldenResult:
    game: Game
    game_dir: Path
    prompt: list[dict]
    autopass_terminal: dict | None
    observer_events: list[dict]


def golden_request(game_dir: Path, decks: Mapping[str, str], *, player_type: str) -> dict:
    """The first player chooses who starts. Preserve seat and deck order."""
    return {
        "gameDir": str(game_dir),
        "gameType": "Two Player Duel",
        "deckType": "Constructed - Legacy",
        "choosingPlayer": next(iter(decks)),
        "skipInitShuffling": True,
        "matchTimeLimit": "NONE",
        "matchBufferTime": "NONE",
        "customStartLife": 0,
        "timeoutSeconds": 240,
        "players": [{"type": player_type, "name": name, "deck": str(REPO_ROOT / deck)} for name, deck in decks.items()],
    }


def run_golden_scenario(
    service: GameService,
    identity: GoldenTestIdentity,
    game_dir: Path,
    *,
    deck_a: str,
    deck_b: str,
    script_a: list[dict],
    script_b: list[dict] | None = None,
    check_export: Callable[[BuiltGameExport], None] | None = None,
) -> GoldenResult:
    """Run the production pilot and a replay or auto-passing opponent on a fresh service game."""
    golden_name = identity.case_id
    player_a_name = identity.player_a_name
    player_b_name = identity.player_b_name
    request = golden_request(game_dir, {player_a_name: deck_a, player_b_name: deck_b}, player_type="agent")

    # The service must cancel the table before the executor waits for a blocked player.
    with ThreadPoolExecutor(max_workers=2) as pool, ExitStack() as scope:
        with timed_phase(golden_name, "game_start"):
            game = scope.enter_context(service.play(request))
        seat_a, seat_b = game.seats
        assert (seat_a.name, seat_b.name) == (player_a_name, player_b_name)
        _write_game_meta(
            game_dir, request["gameType"], request["deckType"], player_a_name, deck_a, player_b_name, deck_b
        )
        with timed_phase(golden_name, "replay"):
            pilot = pool.submit(
                _run_pilot_on_bridge, BridgeSession(seat_a.endpoint), script_a, game_dir, player_a_name, deck_a
            )
            bridge_b = BridgeSession(seat_b.endpoint)
            if script_b is None:
                opponent = pool.submit(_run_opponent_autopass, bridge_b)
            else:
                opponent = pool.submit(_run_scripted_opponent, bridge_b, script_b)
            deadline = time.monotonic() + 180
            done, _ = wait([pilot, opponent], timeout=180, return_when=FIRST_COMPLETED)
            if opponent in done and pilot not in done:
                opponent.result()
            prompt_a = pilot.result(timeout=deadline - time.monotonic())
            autopass_terminal = opponent.result(timeout=deadline - time.monotonic())

        with timed_phase(golden_name, "game_release"):
            scope.close()
            observer_events = _assert_released_game(game_dir, game)
        record_rss_snapshot(f"{golden_name}_post_replay", {"service": service.pid})

    # Chat uses the XMage login while game views use the requested player name.
    canonical_name_map = {
        player_a_name: "TestPlayer",
        player_b_name: "Opponent",
        seat_a.login: "TestPlayer",
        seat_b.login: "Opponent",
    }

    with timed_phase(golden_name, "export_build"):
        export_data = build_export(game_dir)

    # Check the actual game before update mode can bless a broken replay.
    if check_export is not None:
        check_export(export_data)

    with timed_phase(golden_name, "prompt_compare"):
        assert_golden_prompt(golden_name, prompt_a, name_map=canonical_name_map)

    with timed_phase(golden_name, "export_compare"):
        assert_golden_export(golden_name, export_data, name_map=canonical_name_map)

    annotated_blunders = _script_blunder_indices(script_a, export_data, player_a_name)
    if annotated_blunders:
        with timed_phase(golden_name, "blunder_extract"):
            decisions = extract_blunder_decisions(export_data, game_dir)
        with timed_phase(golden_name, "blunder_prompt_compare"):
            assert_golden_blunder_prompts(
                golden_name,
                export_data,
                annotated_blunders,
                decisions,
                name_map=canonical_name_map,
            )

    return GoldenResult(game, game_dir, prompt_a, autopass_terminal, observer_events)


def _write_game_meta(
    game_dir: Path,
    game_type: str,
    deck_type: str,
    player_a_name: str,
    deck_a: str,
    player_b_name: str,
    deck_b: str,
) -> None:
    """Write game_meta.json so build_export finds harness_epoch and player info."""
    meta = {
        "harness_epoch": HARNESS_EPOCH,
        "season": 1,
        "game_type": game_type,
        "deck_type": deck_type,
        "players": [
            {"type": "pilot", "name": player_a_name, "deck_path": deck_a, "model": "test/golden"},
            {"type": "replay", "name": player_b_name, "deck_path": deck_b},
        ],
    }
    (game_dir / "game_meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def _json_ready(obj: object) -> object:
    """Convert dataclass-backed export records into plain JSON-compatible values."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _json_ready(json_default(obj))
    if isinstance(obj, dict):
        return {key: _json_ready(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_json_ready(value) for value in obj]
    return obj


def _canonicalize_golden_names(obj: object, name_map: Mapping[str, str] | None) -> object:
    """Replace runtime-unique test usernames with stable golden-comparison names."""
    if not name_map:
        return obj
    if isinstance(obj, dict):
        normalized = {key: _canonicalize_golden_names(value, name_map) for key, value in obj.items()}
        log_text = normalized.get("text")
        if not isinstance(log_text, str):
            log_text = normalized.get("log")
        if isinstance(log_text, str) and isinstance(normalized.get("total_length"), int):
            normalized["total_length"] = len(log_text)
        return normalized
    if isinstance(obj, list):
        return [_canonicalize_golden_names(value, name_map) for value in obj]
    if isinstance(obj, str):
        text = obj
        for actual, canonical in name_map.items():
            text = text.replace(actual, canonical)
        return text
    return obj


def _brief(value: object, max_len: int = 80) -> str:
    """Short representation of a JSON value for diff output."""
    value = _json_ready(value)
    if isinstance(value, str):
        r = repr(value)
        if len(r) > max_len:
            return r[: max_len - 3] + "..."
        return r
    s = json.dumps(value, sort_keys=True, ensure_ascii=False, default=json_default)
    if len(s) > max_len:
        return s[: max_len - 3] + "..."
    return s


def _json_diff(expected: object, actual: object, path: str = "", max_diffs: int = 30) -> list[str]:
    """Structural diff between two parsed JSON values.

    Returns a list of human-readable diff lines with JSON paths, e.g.:
        decisions[0].message: "Play instants" -> "Play instants and abilities"
        actions: 3 items -> 4 items
          [3]: + {"seq": 8, "type": "turn_change"}
    """
    diffs: list[str] = []

    def _recurse(exp: object, act: object, p: str) -> None:
        if len(diffs) >= max_diffs:
            return
        if type(exp) is not type(act):
            diffs.append(f"  {p}: {_brief(exp)} -> {_brief(act)}")
            return
        if isinstance(exp, dict):
            assert isinstance(act, dict)
            exp_keys = set(exp.keys())
            act_keys = set(act.keys())
            for k in sorted(exp_keys - act_keys):
                if len(diffs) >= max_diffs:
                    return
                child = f"{p}.{k}" if p else k
                diffs.append(f"  {child}: - {_brief(exp[k])}")
            for k in sorted(act_keys - exp_keys):
                if len(diffs) >= max_diffs:
                    return
                child = f"{p}.{k}" if p else k
                diffs.append(f"  {child}: + {_brief(act[k])}")
            for k in sorted(exp_keys & act_keys):
                if len(diffs) >= max_diffs:
                    return
                child = f"{p}.{k}" if p else k
                _recurse(exp[k], act[k], child)
        elif isinstance(exp, list):
            assert isinstance(act, list)
            if len(exp) != len(act):
                diffs.append(f"  {p}: {len(exp)} items -> {len(act)} items")
            min_len = min(len(exp), len(act))
            for i in range(min_len):
                if len(diffs) >= max_diffs:
                    return
                _recurse(exp[i], act[i], f"{p}[{i}]")
            for i in range(min_len, len(exp)):
                if len(diffs) >= max_diffs:
                    return
                diffs.append(f"  {p}[{i}]: - {_brief(exp[i])}")
            for i in range(min_len, len(act)):
                if len(diffs) >= max_diffs:
                    return
                diffs.append(f"  {p}[{i}]: + {_brief(act[i])}")
        elif exp != act:
            diffs.append(f"  {p}: {_brief(exp)} -> {_brief(act)}")

    _recurse(expected, actual, path)
    if len(diffs) >= max_diffs:
        diffs.append(f"  ... (truncated, {max_diffs}+ differences)")
    return diffs


def _normalize_prompt_for_golden(obj: object) -> object:
    """Normalize prompt payloads for deterministic golden comparisons.

    - Parse embedded JSON strings and re-serialize with sorted keys.
    """
    obj = _json_ready(obj)
    if isinstance(obj, dict):
        return {key: _normalize_prompt_for_golden(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_normalize_prompt_for_golden(item) for item in obj]
    if isinstance(obj, str):
        try:
            parsed = json.loads(obj)
        except json.JSONDecodeError:
            return obj
        return _normalize_prompt_for_golden(parsed)
    return obj


def assert_golden_prompt(name: str, actual: list[dict], *, name_map: Mapping[str, str] | None = None) -> None:
    """Compare prompt messages against golden file, or update in UPDATE_GOLDEN mode."""
    normalized = _normalize_prompt_for_golden(actual)
    normalized = _canonicalize_golden_names(normalized, name_map)
    actual_json5 = dumps_json5(normalized, sort_keys=True)
    golden_file = GOLDEN_DIR / f"{name}.json5"

    if UPDATE_MODE:
        golden_file.parent.mkdir(parents=True, exist_ok=True)
        golden_file.write_text(actual_json5 + "\n")
        print(f"Updated golden file: {golden_file}")
        return

    assert golden_file.exists(), f"Golden file not found: {golden_file}\nRun 'make regen-golden' to generate it."

    expected = golden_file.read_text().rstrip()
    if expected != actual_json5:
        expected_obj = loads_json5(expected)
        actual_obj = loads_json5(actual_json5)
        diff_lines = _json_diff(expected_obj, actual_obj)
        diff_text = "\n".join(diff_lines)
        raise AssertionError(
            f"Golden file mismatch: {name}.json5\nRun 'make regen-golden' to regenerate.\n\n{diff_text}"
        )


def _normalize_embedded_json(obj: object) -> object:
    """Normalize embedded JSON strings for deterministic key order.

    MCP tool results are serialized as JSON strings within the export data.
    The key order in these strings can vary between runs (e.g. {"blocks":"p10","id":"p7"}
    vs {"id":"p7","blocks":"p10"}). Parse and re-serialize with sorted keys.
    """
    obj = _json_ready(obj)
    if isinstance(obj, dict):
        return {k: _normalize_embedded_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_embedded_json(item) for item in obj]
    if isinstance(obj, str):
        if not obj.startswith(("{", "[")):
            return obj
        try:
            parsed = json.loads(obj)
            return _normalize_embedded_json(parsed)
        except (json.JSONDecodeError, ValueError):
            return obj
    return obj


def _strip_volatile(data: dict) -> None:
    """Remove only genuinely non-semantic run-to-run noise from export data."""
    # Top-level volatile fields
    data.pop("timestamp", None)

    # Keep critical errors visible in goldens; only strip their wall-clock time.
    for error in data.get("errors", []):
        if isinstance(error, dict):
            error.pop("ts", None)
        else:
            error.ts = None

    # Strip volatile fields from player summaries — convert dataclass instances
    # to plain dicts so downstream json.dumps works.
    players = data.get("players", [])
    for i, player in enumerate(players):
        if dataclasses.is_dataclass(player) and not isinstance(player, type):
            d = json_default(player)
            assert isinstance(d, dict), f"expected json_default(player) to return dict, got {d!r}"
            d.pop("thinking_time_secs", None)
            players[i] = d
        elif isinstance(player, dict):
            player.pop("thinking_time_secs", None)

    # Strip ts from actions
    for action in data.get("actions", []):
        if isinstance(action, dict):
            action.pop("ts", None)
        else:
            action.ts = None

    # Keep the export's canonical order. Decisions index this exact array.
    llm_events = data.get("llm_events", [])
    for i, event in enumerate(llm_events):
        if dataclasses.is_dataclass(event) and not isinstance(event, type):
            source_keys: frozenset[str] | None = getattr(event, "_source_keys", None)
            if source_keys is not None:
                d = {f.name: getattr(event, f.name) for f in dataclasses.fields(event) if f.name in source_keys}
                extra: dict[str, object] | None = getattr(event, "_extra", None)
                if extra:
                    d.update(extra)
                llm_events[i] = d
            else:
                llm_events[i] = {
                    f.name: getattr(event, f.name)
                    for f in dataclasses.fields(event)
                    if getattr(event, f.name) is not None
                }
    for event in llm_events:
        event.pop("ts", None)
        event.pop("latency_ms", None)

    # Same for llmTrace.
    for event in data.get("llmTrace", []):
        event.pop("ts", None)
    data.get("llmTrace", []).sort(key=lambda e: (e.get("seq", 0), e.get("player", "")))


def _normalize_export_for_golden(export_data: dict, *, name_map: Mapping[str, str] | None = None) -> dict:
    """Return a deterministic export copy for golden comparison."""
    normalized = _json_ready(export_data)
    assert isinstance(normalized, dict), f"expected export normalization to produce an object, got {normalized!r}"
    _strip_volatile(normalized)
    normalized = _normalize_embedded_json(normalized)
    normalized = _canonicalize_golden_names(normalized, name_map)
    # Round-trip through JSON to convert dataclass instances to plain dicts
    return json.loads(json.dumps(normalized, default=json_default))


def assert_golden_export(name: str, export_data: dict, *, name_map: Mapping[str, str] | None = None) -> None:
    """Compare export data against a golden file."""
    normalized_export = _normalize_export_for_golden(export_data, name_map=name_map)
    actual_json5 = dumps_json5(normalized_export, sort_keys=True)
    golden_file = GOLDEN_EXPORTS_DIR / f"{name}.json5"

    if UPDATE_MODE:
        golden_file.parent.mkdir(parents=True, exist_ok=True)
        golden_file.write_text(actual_json5 + "\n")
        print(f"Updated golden export: {golden_file}")
        return

    assert golden_file.exists(), f"Golden export file not found: {golden_file}\nRun 'make regen-golden' to generate it."

    expected = golden_file.read_text().rstrip()
    if expected != actual_json5:
        expected_obj = loads_json5(expected)
        diff_lines = _json_diff(expected_obj, normalized_export)
        diff_text = "\n".join(diff_lines)
        raise AssertionError(
            f"Golden export mismatch: {name}.json5\nRun 'make regen-golden' to regenerate.\n\n{diff_text}"
        )


def _script_blunder_indices(script: list[dict], game: BuiltGameExport, player: str) -> list[int]:
    """Follow annotated calls to the decision they answered, including chained choices."""
    if not any(step.get("golden_blunder") for step in script):
        return []
    assert game.decisions
    calls = [
        (i, event)
        for i, event in enumerate(game.llm_events)
        if event.type == "tool_call" and event.player == player and event.tool == "choose_action"
    ]
    steps = [step for step in script if step.get("name") == "choose_action"]
    indices = []
    for step, (event_idx, call) in zip(steps, calls, strict=True):
        if step.get("golden_blunder"):
            assert call.args == step["arguments"]
            # A choose_action reply can simultaneously be the source (index 0)
            # of the next choice. The annotation is about the preceding prompt.
            matches = [d for d in game.decisions if event_idx in d.llm_event_indices[1:]]
            assert len(matches) == 1, f"Expected one decision for {player} call {call.mcp_seq}, got {matches}"
            indices.append(matches[0].index)
    return indices


def extract_blunder_decisions(export_data: dict, game_dir: Path) -> list[dict]:
    """Extract decisions for golden blunder prompt comparisons."""
    # Keep the temp export on the validator's canonical game-export path.
    tmp_export = game_dir / "game_blunder_export.json"
    # Golden helpers now receive dataclass-backed exports from the typed loader,
    # so normalize them back to plain JSON before handing off to file-based tools.
    tmp_export.write_text(json.dumps(_json_ready(export_data)))
    try:
        return extract_decisions(str(tmp_export))
    finally:
        tmp_export.unlink()


def assert_golden_blunder_prompts(
    name: str,
    export_data: dict,
    annotated: list[int],
    decisions: list[Decision],
    *,
    name_map: Mapping[str, str] | None = None,
) -> None:
    """Check blunder analysis prompts for annotated decision indices.

    For each annotated ``choose_action`` in the script, builds the blunder
    evaluation prompt (system + user) from the game export and compares against
    golden reference files.  Skips entirely if no script steps are annotated.
    """
    if not annotated:
        return

    # Build prompt context
    overview = game_overview(export_data)
    snapshots = export_data.snapshots
    actions = export_data.actions
    abt = actions_by_turn(actions)
    num_players = len(export_data.players)

    # Oracle cache: load from golden dir, or generate in update mode
    golden_dir = GOLDEN_BLUNDER_DIR / name
    oracle_cache_path = golden_dir / "oracle_cache.json5"

    if UPDATE_MODE:
        all_names = collect_card_names(export_data)
        oracle_texts = get_oracle_texts(sorted(all_names))
        golden_dir.mkdir(parents=True, exist_ok=True)
        oracle_cache_path.write_text(dumps_json5(oracle_texts, sort_keys=True) + "\n")
    else:
        assert oracle_cache_path.exists(), (
            f"Oracle cache missing: {oracle_cache_path}\nRun 'make regen-golden' to generate."
        )
        oracle_texts = loads_json5(oracle_cache_path.read_text())

    by_index = {decision_index(d): d for d in decisions}

    for idx in annotated:
        assert idx in by_index, (
            f"Decision index {idx} not found in extracted decisions for {name}. "
            f"Available indices: {sorted(by_index.keys())}"
        )
        decision = by_index[idx]
        system, user = build_decision_prompt(
            overview=overview,
            decision=decision,
            oracle_texts=oracle_texts,
            snapshots=snapshots,
            actions_by_turn=abt,
            num_players=num_players,
            all_actions=actions,
        )

        actual = {
            "decision_index": idx,
            "turn": decision.get("turn"),
            "phase": decision.get("phase"),
            "player": decision["player"],
            "message": decision.get("message", ""),
            "system": system,
            "user": user,
        }
        actual = _canonicalize_golden_names(actual, name_map)

        golden_file = golden_dir / f"decision_{idx}.json5"
        actual_json5 = dumps_json5(actual) + "\n"

        if UPDATE_MODE:
            golden_file.write_text(actual_json5)
            print(f"Updated golden blunder prompt: {golden_file}")
            continue

        assert golden_file.exists(), (
            f"Golden blunder prompt missing: {golden_file}\nRun 'make regen-golden' to generate."
        )
        expected = loads_json5(golden_file.read_text())

        if actual["system"] != expected["system"]:
            raise AssertionError(
                f"Blunder system prompt changed for {name} decision {idx}\nRun 'make regen-golden' to regenerate."
            )
        if actual["user"] != expected["user"]:
            raise AssertionError(
                f"Blunder user message changed for {name} decision {idx}\nRun 'make regen-golden' to regenerate."
            )
