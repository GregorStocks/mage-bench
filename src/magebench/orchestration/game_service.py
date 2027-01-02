"""Launch a local XMage game service and use its authenticated control API."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx2

from magebench.common.process_manager import jvm_oom_preexec_fn, kill_tree

# The service can spend 30 seconds finishing a table and another 30 draining seats.
_CLEANUP_SECONDS = 90
_WATCH_PRINT_LOCK = threading.Lock()


@dataclass(frozen=True)
class SeatStatus:
    phase: str
    decision: int | None = None


@dataclass(frozen=True)
class Seat:
    name: str
    login: str
    endpoint: str = field(repr=False)

    def status(self) -> SeatStatus:
        """Probe only this seat. Never log or proxy its URL, or use a gameplay tool as a heartbeat."""
        url = urlsplit(self.endpoint)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.port is None:
            raise ValueError(f"Expected a local service endpoint for {self.name}")
        try:
            with closing(HTTPConnection(url.hostname, url.port, timeout=5)) as connection:
                connection.request(
                    "POST",
                    url.path,
                    body=b'{"jsonrpc":"2.0","method":"magebench/seatStatus","id":1}',
                    headers={"Content-Type": "application/json"},
                )
                with connection.getresponse() as response:
                    if response.status == 410:
                        return SeatStatus("finished")
                    if response.status != 200:
                        raise RuntimeError(f"Seat status for {self.name} returned HTTP {response.status}")
                    reply = json.load(response)
        except HTTPException as error:
            raise RuntimeError(f"Failed to read seat status for {self.name}") from error
        if "error" in reply:
            raise RuntimeError(f"Seat status failed for {self.name}: {reply['error']}")
        status = reply["result"]
        phase = status["phase"]
        if phase == "deciding":
            decision = status["decision"]
            if type(decision) is not int or decision < 1:
                raise ValueError(f"Invalid decision number for {self.name}")
            return SeatStatus(phase, decision)
        if phase not in ("initializing", "waiting", "finished"):
            raise ValueError(f"Unknown seat phase for {self.name}: {phase!r}")
        return SeatStatus(phase)


@dataclass
class Game:
    game_id: str
    xmage_game_id: str
    seats: tuple[Seat, ...]
    winner: str | None = field(init=False, default=None)


@dataclass(frozen=True)
class GameService:
    """The controller owns the process. Workers need only this connection information."""

    pid: int
    url: str
    token: str = field(repr=False)

    def _request(self, method: str, path: str, timeout: int, body: dict | None = None) -> dict:
        response = httpx2.request(
            method,
            self.url + path,
            headers={"Authorization": f"Bearer {self.token}"},
            json=body,
            timeout=timeout,
            trust_env=False,
        )
        expected = (200, 202) if "/await?" in path else (200, 201)
        if response.status_code not in expected:
            raise RuntimeError(f"{method} {path} returned HTTP {response.status_code}: {response.text}")
        record = response.json()
        if not isinstance(record, dict):
            raise ValueError(f"Expected a JSON object from {method} {path}")
        return record

    def create(self, request: dict) -> Game:
        record = self._request("POST", "/games", request["timeoutSeconds"] + _CLEANUP_SECONDS, request)
        # A CPU-only game can already be finishing by the time the HTTP request returns.
        if record["status"] not in ("running", "closing", "completed"):
            raise RuntimeError(f"Game {record['gameId']} {record['status']} during startup: {record['error']}")
        # Concurrent POSTs can finish together. Keep each command on its own line.
        with _WATCH_PRINT_LOCK:
            print(f"Watch game: {record['watchCommand']}", flush=True)
        return Game(record["gameId"], record["xmageGameId"], tuple(Seat(**seat) for seat in record["seats"]))

    def cancel(self, game: Game) -> None:
        record = self._request("DELETE", f"/games/{game.game_id}", _CLEANUP_SECONDS)
        if record["status"] not in ("cancelled", "completed"):
            raise RuntimeError(f"Game {game.game_id} {record['status']} during cancellation: {record['error']}")

    @contextmanager
    def play(self, request: dict, *, check_players: Callable[[], None] | None = None) -> Iterator[Game]:
        """Publish the result only after release. Cancel before the caller joins any blocked player threads."""
        game = self.create(request)
        try:
            yield game
            # Short long-polls let a failed player abort its table even when XMage
            # is waiting for that player's decision. Replays can wait in one call.
            timeout = 1 if check_players is not None else request["timeoutSeconds"] + _CLEANUP_SECONDS
            while True:
                if check_players is not None:
                    check_players()
                result = self._request("GET", f"/games/{game.game_id}/await?timeout={timeout}", timeout + 5)
                if result["status"] not in ("running", "closing"):
                    break
                if check_players is None:
                    raise TimeoutError(f"Game still running after {timeout}s: {game.game_id}")
        except BaseException as primary:
            try:
                self.cancel(game)
            except (httpx2.HTTPError, RuntimeError, ValueError, KeyError) as cleanup:
                primary.add_note(f"Failed to cancel game {game.game_id}: {cleanup}")
            raise
        if result["status"] != "completed":
            raise RuntimeError(f"Game {game.game_id} {result['status']}: {result['error']}")

        game.winner = result["winner"]


def _wait_for_service(proc: subprocess.Popen[bytes], run: Path, timeout: float) -> GameService:
    # The service renames this file atomically after all clients have connected.
    ready = run / "service" / "service.json"
    deadline = time.monotonic() + timeout
    while not ready.exists():
        if proc.poll() is not None:
            raise RuntimeError(f"Game service exited {proc.returncode} during startup. See {run / 'service.log'}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Game service did not start within {timeout}s. See {run / 'service.log'}")
        time.sleep(0.05)
    return GameService(pid=proc.pid, **json.loads(ready.read_text()))


@contextmanager
def _service_package(project_root: Path, run_dir: Path) -> Iterator[Path]:
    """Snapshot the manifest and its relative classpath once per service, including all workers."""
    target = project_root / "Mage.GameService" / "target"
    lock = project_root / "tmp" / "mvn.lock"
    lock.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=run_dir, prefix="runtime-") as runtime:
        jar = Path(runtime) / "mage-game-service.jar"
        # Share the Makefile's MVN_LOCKED lock only while reading the package.
        # Hard links would still be vulnerable to Maven overwriting a jar in place.
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            shutil.copyfile(target / jar.name, jar)
            shutil.copytree(target / "lib", jar.parent / "lib")
        yield jar


@contextmanager
def start_game_service(
    project_root: Path, *, tables: int, agents_per_table: int, run_dir: Path, allowed_sets: str | None = None
) -> Iterator[GameService]:
    """Start the packaged service once and reap it even if readiness or shutdown fails."""
    run_dir.mkdir(mode=0o700, parents=True)
    print(f"Game service logs in {run_dir}", flush=True)
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    with _service_package(project_root, run_dir) as jar, (run_dir / "service.log").open("wb") as log:
        command = [
            "java",
            *([f"-Dxmage.sets.allowed={allowed_sets}"] if allowed_sets is not None else []),
            "-jar",
            str(jar),
            str(run_dir / "service"),
            str(tables),
            str(agents_per_table),
        ]
        proc = subprocess.Popen(
            command,
            cwd=project_root,
            start_new_session=True,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            preexec_fn=jvm_oom_preexec_fn(),
        )
        try:
            service = _wait_for_service(proc, run_dir, timeout=420)
            try:
                yield service
            finally:
                service._request("POST", "/shutdown", _CLEANUP_SECONDS)
                if proc.wait(timeout=40) != 0:
                    raise RuntimeError(f"Game service exited {proc.returncode}. See {run_dir / 'service.log'}")
        finally:
            if proc.poll() is None:
                kill_tree(proc.pid)
                proc.wait()
