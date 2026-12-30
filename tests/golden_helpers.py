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
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import psutil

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
from magebench.common.port import find_available_port, wait_for_port
from magebench.common.process_manager import jvm_oom_preexec_fn, kill_tree
from magebench.game.export_game import build_export
from magebench.game.game_export_types import Decision, json_default
from magebench.game.game_log import GameLogWriter
from magebench.game.harness_epoch import HARNESS_EPOCH
from magebench.pilot.pilot import DEFAULT_MODEL, run_pilot_loop
from magebench.pilot.pilot_bridge import mcp_tools_to_openai
from magebench.pilot.prompts import load_prompts
from magebench.pilot.replay import (
    _is_meta_script_step,
    _run_meta_script_step,
    execute_replay_script,
)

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
_observed_process_pids: dict[str, int] = {}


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


def register_observed_process(label: str, pid: int) -> None:
    """Register a process tree for later RSS snapshots."""
    _observed_process_pids[label] = pid


def unregister_observed_process(label: str) -> None:
    """Stop tracking a previously registered process."""
    _observed_process_pids.pop(label, None)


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


def record_registered_rss_snapshot(label: str, process_labels: Iterable[str] | None = None) -> None:
    """Capture RSS for a subset of registered processes, preserving label order."""
    if process_labels is None:
        selected = dict(_observed_process_pids)
    else:
        selected = {
            process_label: _observed_process_pids[process_label]
            for process_label in process_labels
            if process_label in _observed_process_pids
        }
    record_rss_snapshot(label, selected)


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
        f"Peak total RSS: {_format_rss_bytes(peak_snapshot.total_rss_bytes)} at {peak_snapshot.label}",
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
SPECTATOR_READY_TIMEOUT_SECONDS = 240
# Must stay above BridgeCallbackHandler.KEEPALIVE_CONCEDE_WAIT_SECONDS so
# cleanup doesn't time out while Java is still waiting for GAME_OVER.
CONCEDE_TIMEOUT_SECONDS = 20
_KEEP_ALIVE_TOOLS = {"join_table", "await_game_start"}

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


# Main classes for direct java -cp launches (from each module's pom.xml exec-maven-plugin config)
MAIN_CLASS_OBSERVER = "mage.client.observer.ObserverMain"
MAIN_CLASS_BRIDGE = "mage.client.bridge.BridgeClient"
MAIN_CLASS_SERVER = "mage.server.Main"

# ---------------------------------------------------------------------------
# Classpath computation (cached per module within a pytest session)
# ---------------------------------------------------------------------------

_classpath_cache: dict[str, str] = {}
_reactor_module_cache: dict[Path, dict[str, Path]] = {}


def _find_reactor_modules(project_root: Path) -> dict[str, Path]:
    """Map artifactId -> target/classes Path for all reactor modules.

    Walks the Maven reactor structure by following ``<module>`` declarations
    in pom.xml files.  Only includes modules that have a compiled
    ``target/classes`` directory.  Results are cached per *project_root*.
    """
    if project_root in _reactor_module_cache:
        return _reactor_module_cache[project_root]

    modules: dict[str, Path] = {}

    def _scan(parent_dir: Path) -> None:
        pom = parent_dir / "pom.xml"
        if not pom.exists():
            return
        content = pom.read_text()

        # Extract this module's artifactId (first <artifactId> after </parent>).
        parent_end = content.find("</parent>")
        search_text = content[parent_end:] if parent_end >= 0 else content
        m = re.search(r"<artifactId>([^<]+)</artifactId>", search_text)
        if m:
            classes_dir = parent_dir / "target" / "classes"
            if classes_dir.is_dir():
                modules[m.group(1)] = classes_dir

        # Recurse into child modules.
        for child in re.findall(r"<module>([^<]+)</module>", content):
            _scan(parent_dir / child)

    _scan(project_root)
    _reactor_module_cache[project_root] = modules
    return modules


def _replace_reactor_jars(dep_classpath: str, project_root: Path) -> str:
    """Replace ``~/.m2/repository`` JARs for reactor modules with ``target/classes``.

    Scans each colon-separated classpath entry for JARs under
    ``org/mage/<artifactId>/`` and swaps them for the module's compiled
    classes directory when available.
    """
    reactor = _find_reactor_modules(project_root)
    if not reactor:
        return dep_classpath

    entries = dep_classpath.split(":")
    resolved: list[str] = []
    for entry in entries:
        replaced = False
        for artifact_id, classes_dir in reactor.items():
            # Match ~/.m2/repository/org/mage/<artifactId>/<version>/<file>.jar
            if entry.endswith(".jar") and f"/org/mage/{artifact_id}/" in entry:
                resolved.append(str(classes_dir))
                replaced = True
                break
        if not replaced:
            resolved.append(entry)
    return ":".join(resolved)


def compute_module_classpath(project_root: Path, module: str) -> str:
    """Compute the Java classpath for a Maven module, cached per session.

    Runs ``mvn dependency:build-classpath`` on first call per module, then
    returns the cached result on subsequent calls. The classpath includes
    the module's own ``target/classes`` directory prepended to the dependency
    classpath.  Reactor module JARs from ``~/.m2/repository`` are replaced
    with their ``target/classes`` directories to avoid stale-JAR issues.
    """
    if module in _classpath_cache:
        return _classpath_cache[module]
    module_dir = project_root / module
    cp_file = module_dir / "target" / "classpath.txt"
    result = subprocess.run(
        ["mvn", "-q", "dependency:build-classpath", f"-Dmdep.outputFile={cp_file}"],
        cwd=module_dir,
        capture_output=True,
        text=True,
        preexec_fn=jvm_oom_preexec_fn(),
    )
    assert result.returncode == 0, f"Failed to compute classpath for {module}: {result.stderr}"
    dep_classpath = cp_file.read_text().strip()
    dep_classpath = _replace_reactor_jars(dep_classpath, project_root)
    classpath = f"{module_dir / 'target' / 'classes'}:{dep_classpath}"
    _classpath_cache[module] = classpath
    return classpath


def _build_java_cmd(
    classpath: str,
    main_class: str,
    system_props: dict[str, str],
    *,
    max_heap: str | None = None,
    max_metaspace: str | None = None,
) -> list[str]:
    """Build a ``java -cp`` command with JVM flags and system properties."""
    jvm_flags = ["--add-opens=java.base/java.io=ALL-UNNAMED", "-Djava.awt.headless=true"]
    if max_heap is not None:
        jvm_flags.append(f"-Xmx{max_heap}")
    if max_metaspace is not None:
        jvm_flags.append(f"-XX:MaxMetaspaceSize={max_metaspace}")
    if sys.platform == "darwin":
        jvm_flags.append("-Dapple.awt.UIElement=true")
    cmd = ["java", *jvm_flags]
    for k, v in system_props.items():
        cmd.append(f"-D{k}={v}")
    cmd.extend(["-cp", classpath, main_class])
    return cmd


def headless_java_env() -> dict[str, str]:
    """Run the same JVMs on a desktop and on a machine with no display server."""
    return {key: value for key, value in os.environ.items() if key not in {"DISPLAY", "WAYLAND_DISPLAY"}}


def stop_client(proc: subprocess.Popen, timeout: int) -> None:
    """EOF terminates keepAlive clients. A crash or hung process fails teardown."""
    assert proc.stdin is not None
    proc.stdin.close()
    try:
        status = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        raise
    assert status == 0, f"Client {proc.pid} exited with status {status}"


# ---------------------------------------------------------------------------
# Persistent process wrappers for session-scoped JVM reuse
# ---------------------------------------------------------------------------


class BridgeSession:
    """Persistent MCP bridge JVM accessed via JSON-RPC over HTTP.

    Sends JSON-RPC requests to the bridge's MCP HTTP server and receives
    responses with natural HTTP timeouts. Avoids the MCP SDK's subprocess
    management so we can keep the JVM alive across multiple golden tests.
    """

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

    def initialize(self) -> dict:
        return self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})

    def list_tool_defs(self) -> list[dict]:
        """Return raw MCP tool definitions."""
        result = self._rpc("tools/list", {})
        return result["tools"]

    def list_tools(self) -> list[str]:
        """Return names of available MCP tools."""
        return [t["name"] for t in self.list_tool_defs()]

    def call_tool(self, name: str, arguments: dict | None = None, timeout: int | None = None) -> str:
        """Call an MCP tool and return the result text (matches execute_tool() return format)."""
        kwargs: dict = {"name": name, "arguments": arguments or {}}
        rpc_kwargs: dict = {}
        if timeout is not None:
            rpc_kwargs["timeout"] = timeout
        result = self._rpc("tools/call", kwargs, **rpc_kwargs)
        return result["content"][0]["text"]


@dataclasses.dataclass(frozen=True)
class GoldenSeat:
    """A case's in-game player and the worker connection occupying that seat."""

    player_name: str
    login: str
    label: str
    session: BridgeSession

    def join(self, table_id: str, deck: Path) -> None:
        response = self.session.call_tool(
            "join_table",
            {"deck_path": str(deck), "table_id": table_id, "player_name": self.player_name},
        )
        assert json.loads(response)["joined"], f"{self.label} did not join {table_id}"

    def await_game_start(self, table_id: str) -> str:
        response = self.session.call_tool("await_game_start", {"table_id": table_id})
        return json.loads(response)["game_id"]

    def concede(self) -> None:
        response = self.session.call_tool("concede", timeout=CONCEDE_TIMEOUT_SECONDS)
        if not json.loads(response)["success"]:
            raise RuntimeError(f"{self.label} did not confirm game end or cancellation")


def _slice_log_bytes(path: Path, offset: int) -> bytes:
    with path.open("rb") as stream:
        assert offset <= path.stat().st_size, f"Live log truncated during a case: {path}"
        stream.seek(offset)
        return stream.read()


@dataclasses.dataclass(frozen=True)
class BridgeLogOffsets:
    """Byte offsets into the current live bridge log files for one test."""

    bridge_log_path: Path
    bridge_log_offset: int
    bridge_event_log_path: Path
    bridge_event_log_offset: int


class BridgeManager:
    """Own one bridge JVM and its XMage login for the entire worker."""

    def __init__(
        self,
        server: str,
        port: int,
        project_root: Path,
        username: str = "TestPlayer",
        label: str = "bridge",
    ) -> None:
        self._server = server
        self._port = port
        self._project_root = project_root
        self._username = username
        self._label = label
        self.session: BridgeSession | None = None
        self._proc: subprocess.Popen | None = None
        self._log_fh: object | None = None
        self._current_log_path: Path | None = None
        self._current_event_log_path: Path | None = None

    def _log_dir(self) -> Path:
        return self._project_root / "tmp" / f"golden-{self._label}"

    @contextmanager
    def seat(self, player_name: str, case_label: str) -> Generator[GoldenSeat, None, None]:
        assert self.session is not None, f"Bridge {self._label} has not started"
        offsets = self.capture_log_offsets()
        try:
            yield GoldenSeat(player_name, self._username, case_label, self.session)
        finally:
            self.write_test_log_snapshots(case_label, offsets)

    def _prepare_live_log_path(self, filename: str = "bridge.log") -> Path:
        """Preserve logs from earlier runs in this worktree."""
        log_dir = self._log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        live_log = log_dir / filename
        suffix = "".join(live_log.suffixes)
        stem = live_log.name[: -len(suffix)] if suffix else live_log.name
        if live_log.exists():
            archive_index = 1
            while True:
                archived_log = log_dir / f"{stem}.{archive_index}{suffix}"
                if not archived_log.exists():
                    live_log.rename(archived_log)
                    break
                archive_index += 1
        if filename == "bridge.log":
            self._current_log_path = live_log
        if filename == "bridge-events.jsonl":
            self._current_event_log_path = live_log
        return live_log

    @staticmethod
    def _sanitize_snapshot_stem(golden_name: str) -> str:
        stem = re.sub(r"[^0-9A-Za-z_.-]+", "_", golden_name).strip("._")
        assert stem, "golden_name must contain at least one filename-safe character"
        return stem

    def capture_log_offsets(self) -> BridgeLogOffsets:
        """Capture the current end offsets so one test can snapshot only its own log slice."""
        assert self._current_log_path is not None, "Bridge log path must be set before capturing offsets"
        assert self._current_event_log_path is not None, "Bridge event log path must be set before capturing offsets"
        return BridgeLogOffsets(
            bridge_log_path=self._current_log_path,
            bridge_log_offset=self._current_log_path.stat().st_size,
            bridge_event_log_path=self._current_event_log_path,
            bridge_event_log_offset=self._current_event_log_path.stat().st_size,
        )

    def write_test_log_snapshots(self, golden_name: str, offsets: BridgeLogOffsets) -> tuple[Path, Path]:
        """Write per-test bridge log slices alongside the live session log files."""
        snapshot_stem = self._sanitize_snapshot_stem(golden_name)
        bridge_snapshot = self._prepare_live_log_path(f"{snapshot_stem}.bridge.log")
        bridge_snapshot.write_bytes(_slice_log_bytes(offsets.bridge_log_path, offsets.bridge_log_offset))
        event_snapshot = self._prepare_live_log_path(f"{snapshot_stem}.bridge-events.jsonl")
        event_snapshot.write_bytes(_slice_log_bytes(offsets.bridge_event_log_path, offsets.bridge_event_log_offset))
        return bridge_snapshot, event_snapshot

    def start(self, env: Mapping[str, str]) -> None:
        """Start the bridge JVM and initialize MCP session."""
        tmp_dir = self._log_dir()
        tmp_dir.mkdir(parents=True, exist_ok=True)

        bridge_log = self._prepare_live_log_path()
        bridge_event_log = self._prepare_live_log_path("bridge-events.jsonl")

        bridge_event_log.write_bytes(b"")
        with timed_phase("session", f"{self._label}_classpath"):
            bridge_cp = compute_module_classpath(self._project_root, "Mage.Client.Bridge")
        with timed_phase("session", f"{self._label}_jvm_startup"), find_available_port(19000) as reservation:
            mcp_port = reservation.port
            bridge_cmd = _build_java_cmd(
                bridge_cp,
                MAIN_CLASS_BRIDGE,
                {
                    "xmage.bridge.server": self._server,
                    "xmage.bridge.port": str(self._port),
                    "xmage.bridge.keepAlive": "true",
                    "xmage.bridge.mcpPort": str(mcp_port),
                    "xmage.bridge.username": self._username,
                    "xmage.bridge.bridgelog": str(bridge_event_log),
                },
                max_heap="256m",
            )
            self._log_fh = open(bridge_log, "w")

            self._proc = subprocess.Popen(
                bridge_cmd,
                cwd=self._project_root / "Mage.Client.Bridge",
                env=env,
                stdin=subprocess.PIPE,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                preexec_fn=jvm_oom_preexec_fn(),
            )

            label = self._label.title()
            print(
                f"{label} JVM started (pid={self._proc.pid}), waiting for MCP on port {mcp_port}...",
                flush=True,
            )
            assert wait_for_port("127.0.0.1", mcp_port, 120), (
                f"Bridge MCP HTTP server did not start on port {mcp_port} within 120s"
            )

        self.session = BridgeSession(f"http://127.0.0.1:{mcp_port}/mcp")
        self.session.initialize()
        print(f"{self._label.title()} MCP initialized via HTTP", flush=True)
        assert self._proc is not None, "Bridge process must exist after successful start"
        register_observed_process(self._label, self._proc.pid)
        record_registered_rss_snapshot(f"{self._label}_ready", [self._label])

    def stop(self) -> None:
        """Close the worker's bridge, including after a partial startup."""
        unregister_observed_process(self._label)
        self.session = None
        try:
            if self._proc is not None:
                stop_client(self._proc, timeout=5)
        finally:
            self._proc = None
            if self._log_fh is not None:
                self._log_fh.close()
                self._log_fh = None


class SpectatorProcess:
    """One observer connection. All control requests identify the case directory."""

    def __init__(self, log_path: Path, *, health_port: int) -> None:
        self.log_path = log_path
        self.health_port = health_port
        self._games: set[str] = set()

    @contextmanager
    def case_log(self, label: str) -> Generator[None, None, None]:
        offset = self.log_path.stat().st_size
        try:
            yield
        finally:
            snapshot = self.log_path.with_name(f"{label}.spectator.log")
            snapshot.write_bytes(_slice_log_bytes(self.log_path, offset))

    def _command(self, command: str, game_dir: Path, timeout: int = 30, **params: object) -> dict:
        body = json.dumps({"gameDir": str(game_dir), "timeout": timeout, **params}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.health_port}/{command}",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout + 5) as response:
                result = json.loads(response.read())
                if "tableId" in params and result["tableId"] != params["tableId"]:
                    raise RuntimeError(f"{command} returned the wrong table: {result}")
                return result
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{command} failed for {game_dir} (HTTP {exc.code}): {exc.read().decode()}") from exc

    def create_table(self, game_dir: Path, players_config: dict, choosing_player: str) -> str:
        return self._command(
            "create-table",
            game_dir,
            timeout=SPECTATOR_READY_TIMEOUT_SECONDS,
            playersConfig=players_config,
            choosingPlayer=choosing_player,
            skipInitShuffling=True,
            winsNeeded=1,
        )["tableId"]

    def start_match(self, game_dir: Path, table_id: str) -> None:
        self._command("start-match", game_dir, tableId=table_id)

    def watch(self, game_dir: Path, table_id: str, game_id: str) -> None:
        if game_id in self._games:
            raise RuntimeError(f"Reused game {game_id} for table {table_id} in {game_dir}")
        self._games.add(game_id)
        self._command("watch", game_dir, timeout=SPECTATOR_READY_TIMEOUT_SECONDS, tableId=table_id, gameId=game_id)

    def wait_for_game_end(self, game_dir: Path, table_id: str) -> None:
        self._command("wait-for-game-end", game_dir, tableId=table_id)

    def finish_game(self, game_dir: Path, table_id: str) -> None:
        self._command("finish-game", game_dir, tableId=table_id)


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
    assert server_end["winner"] in events[-1]["message"]
    assert server_end["life_totals"] == {p["name"]: p["life"] for p in final_view["players"]}

    # The server and observer can assign different IDs to interchangeable
    # copies of a card. Compare each seat's zones, preserving multiplicity.
    def zones(player: dict) -> tuple[list[str], list[tuple[str, bool]]]:
        hand = sorted(card["name"] for card in player["hand"])
        board = sorted((card["name"], card["tapped"]) for card in player["battlefield"])
        return hand, board

    authoritative = {p["name"]: p for p in server_end["state"]["players"]}
    for player in final_view["players"]:
        expected = authoritative[player["name"]]
        assert player["library_count"] == expected["library_size"]
        assert zones(player) == zones(expected)
    return events


def _run_scripted_opponent(bridge: BridgeSession, script: list[dict]) -> None:
    """Replay only the opponent's decisions. The scenario owns logs and concession."""

    async def call_tool(name: str, arguments: dict) -> str:
        return bridge.call_tool(name, arguments)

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
    tool_steps = [step for step in script if not _is_meta_script_step(step)]
    assert tool_steps, "Golden pilot script must contain at least the initial pass_priority"
    first = tool_steps[0]
    assert first.get("name") == "pass_priority", (
        "Golden pilot scripts must start with pass_priority so production prefetch can consume the opening decision."
    )
    assert first.get("arguments", {}) == {}, (
        "Golden pilot scripts must start with pass_priority({}) because the real "
        "pilot prefetch does not send arguments."
    )
    return tool_steps[1:]


def _build_openai_tools_for_pilot(bridge: BridgeSession) -> list[dict]:
    """Build the production OpenAI tool list from the bridge's MCP tool defs."""
    tool_defs = [
        _MCPToolDef(
            name=tool["name"],
            description=tool.get("description", ""),
            input_schema=tool.get("inputSchema"),
        )
        for tool in bridge.list_tool_defs()
        if tool["name"] not in _KEEP_ALIVE_TOOLS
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

    async def call_tool(self, name: str, arguments: dict) -> SimpleNamespace:
        text = self._bridge.call_tool(name, arguments)
        if self._execution_state is not None:
            self._execution_state.last_tool_name = name
            self._execution_state.last_result_text = text
        return SimpleNamespace(content=[SimpleNamespace(text=text)])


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
    last_result_text: str | None = None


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
                last_result_text=self._execution_state.last_result_text if self._execution_state else None,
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

    prompt = capture.last_messages
    assert prompt is not None, "Scripted pilot did not capture a prompt"
    prompt_path = game_dir / f"{player_name}_golden_prompt.json"
    prompt_path.write_text(json.dumps(prompt, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return prompt


def _is_game_over(data: dict) -> bool:
    return bool(data.get("game_over") or data.get("player_dead") or data.get("stop_reason") == "game_over")


def _run_opponent_autopass(bridge: BridgeSession) -> None:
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
        result = bridge.call_tool("pass_priority", {"until": "end_of_turn"})
        data = json.loads(result)
        if _is_game_over(data):
            break
        stop_reason = data.get("stop_reason")
        if stop_reason in ("non_priority_action", "combat", "playable_cards"):
            # pass_priority can't auto-handle these; use choose_action.
            result = bridge.call_tool("choose_action", {"choice": "no"})
            data = json.loads(result)
            if _is_game_over(data):
                break
            # Prompts that don't accept "no" (GAME_CHOOSE_ABILITY,
            # GAME_CHOOSE_CHOICE) need an index — select the first option.
            if not data.get("success") and data.get("retryable"):
                result = bridge.call_tool("choose_action", {"choice": "0"})
                data = json.loads(result)
                if _is_game_over(data):
                    break


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def read_health_port_file(path: Path, timeout: float = 30.0) -> int:
    """Poll for a health port file written by the Java observer and return the port.

    The file is written atomically (rename) by the observer after successfully
    binding the health HTTP server.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            text = path.read_text().strip()
            if text:
                return int(text)
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Health port file {path} was not written within {timeout}s")


def _wait_for_health(port: int, timeout: int = 120) -> None:
    """Wait for observer health endpoint to report lobby ready (long-poll)."""
    url = f"http://127.0.0.1:{port}/health?timeout={timeout}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
        data = json.loads(resp.read())
        if data.get("status") != "ready":
            raise RuntimeError(f"Observer health returned unexpected status: {data}")


def _wait_for_commands(port: int, timeout: int = 120) -> None:
    """Wait for observer startup to reach the keepAlive command-loop phase."""
    url = f"http://127.0.0.1:{port}/wait-for-commands?timeout={timeout}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
        data = json.loads(resp.read())
        if data.get("status") != "ready":
            raise RuntimeError(f"Observer wait-for-commands returned unexpected status: {data}")


def run_golden_scenario(
    server: str,
    port: int,
    project_root: Path,
    game_dir: Path,
    deck_a: str,
    deck_b: str,
    script_a: list[dict],
    golden_name: str,
    bridge_a: GoldenSeat,
    bridge_b: GoldenSeat,
    spectator: SpectatorProcess,
    script_b: list[dict] | None = None,
    game_type: str = "Two Player Duel",
    deck_type: str = "Constructed - Legacy",
) -> list[dict]:
    """Run a golden test scenario with a production pilot and replay opponent.

    Player A uses the real production pilot loop with a scripted fake LLM.
    Player B uses ``script_b`` if provided, otherwise auto-passes every
    priority window until the game ends.
    Player A's prompt is captured and compared against golden files.

    Automatically asserts golden prompt and export comparisons using
    ``golden_name`` as the file identifier.

    Returns the captured prompt messages array (what the LLM would see).
    """
    _ = server, port
    game_dir.mkdir(parents=True)
    player_a_name = bridge_a.player_name
    player_b_name = bridge_b.player_name
    # XMage chat uses the connection login while game views use the seat name.
    canonical_name_map = {
        player_a_name: "TestPlayer",
        player_b_name: "Opponent",
        bridge_a.login: "TestPlayer",
        bridge_b.login: "Opponent",
    }

    _write_game_meta(game_dir, game_type, deck_type, player_a_name, deck_a, player_b_name, deck_b)
    players_config = {
        "players": [
            {"type": "replay", "name": player_a_name, "deck": deck_a},
            {"type": "replay", "name": player_b_name, "deck": deck_b},
        ],
        "gameType": game_type,
        "deckType": deck_type,
    }
    with timed_phase(golden_name, "spectator_command"):
        table_id = spectator.create_table(game_dir, players_config, player_a_name)

    # On failure, abort the game before waiting for blocked replay workers to
    # finish. No worker can outlive its table and issue a tool in the next case.
    with ThreadPoolExecutor(max_workers=2) as pool, ExitStack() as cleanup, ExitStack() as pilot_seat:
        _register_cleanup(cleanup, spectator.finish_game, game_dir, table_id)
        with timed_phase(golden_name, "bridge_join"):
            bridge_a.join(table_id, project_root / deck_a)
            _register_cleanup(pilot_seat, bridge_a.concede)
            bridge_b.join(table_id, project_root / deck_b)
            _register_cleanup(cleanup, bridge_b.concede)
            spectator.start_match(game_dir, table_id)
            game_a = bridge_a.await_game_start(table_id)
            game_b = bridge_b.await_game_start(table_id)
            assert game_a == game_b, f"Bridges disagree on game for table {table_id}: {game_a}, {game_b}"

        with timed_phase(golden_name, "spectator_watch"):
            spectator.watch(game_dir, table_id, game_a)

        with timed_phase(golden_name, "replay"):
            pilot = pool.submit(_run_pilot_on_bridge, bridge_a.session, script_a, game_dir, player_a_name, deck_a)
            if script_b is None:
                opponent = pool.submit(_run_opponent_autopass, bridge_b.session)
            else:
                opponent = pool.submit(_run_scripted_opponent, bridge_b.session, script_b)
            deadline = time.monotonic() + 180
            done, _ = wait([pilot, opponent], timeout=180, return_when=FIRST_COMPLETED)
            if opponent in done and pilot not in done:
                opponent.result()
            prompt_a = pilot.result(timeout=deadline - time.monotonic())
            pilot_seat.close()  # end the game so a blocked opponent can finish
            opponent.result(timeout=deadline - time.monotonic())

        record_registered_rss_snapshot(f"{golden_name}_post_replay")
        with timed_phase(golden_name, "game_end_signal"):
            spectator.wait_for_game_end(game_dir, table_id)

    with timed_phase(golden_name, "prompt_compare"):
        assert_golden_prompt(golden_name, prompt_a, name_map=canonical_name_map)

    with timed_phase(golden_name, "export_build"):
        export_data = build_export(game_dir)

    with timed_phase(golden_name, "export_compare"):
        assert_golden_export(golden_name, export_data, name_map=canonical_name_map)

    annotated_blunders = _script_blunder_indices(script_a)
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

    return prompt_a


def _register_cleanup(stack: ExitStack, action: Callable[..., None], *args: object) -> None:
    """Report cleanup errors without masking an exception from this scenario."""

    def release(_exc_type, primary: BaseException | None, _traceback) -> None:
        try:
            action(*args)
        except Exception as exc:
            if primary is None:
                raise
            primary.add_note(f"{action.__name__} failed during cleanup: {exc}")

    stack.push(release)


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

    # Convert llm_events to dicts (they are dataclass instances after validation)
    # then sort by (seq, player) and strip wall-clock timing fields.
    # Mulligans and concedes have both players acting at the same seq;
    # thread interleaving is nondeterministic so we need a stable sort.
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
    llm_events.sort(key=lambda e: (e.get("seq", 0), e.get("player", "")))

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


def _script_blunder_indices(script: list[dict]) -> list[int]:
    """Walk script steps, return decision indices where ``golden_blunder`` is set.

    Decisions are anchored on ``pass_priority`` / ``get_action_choices`` calls
    (decision sources), not on ``choose_action``.  The first ``choose_action``
    after a decision source resolves that decision; subsequent chained
    ``choose_action`` calls (e.g. targeting after a cast) are part of the same
    decision and do NOT increment the index.

    Place ``golden_blunder`` on the *first* ``choose_action`` after a decision
    source — that's the one whose decision index is captured.
    """
    indices: list[int] = []
    decision_idx = 0
    after_decision_source = False

    for step in script:
        name = step.get("name")
        if name in ("pass_priority", "get_action_choices"):
            after_decision_source = True
        elif name == "choose_action":
            if after_decision_source:
                # First choose_action after a decision source = new decision
                if step.get("golden_blunder"):
                    indices.append(decision_idx)
                decision_idx += 1
                after_decision_source = False
            else:
                # Chained choose_action (targeting, second cast, etc.)
                # — still part of previous decision, don't increment.
                assert not step.get("golden_blunder"), (
                    "golden_blunder on chained choose_action (step has no preceding "
                    "pass_priority/get_action_choices). Annotate the first choose_action "
                    "of the decision instead."
                )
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
