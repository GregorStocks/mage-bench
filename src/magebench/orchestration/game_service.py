"""Launch a local XMage game service and use its authenticated control API."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

from magebench.common.process_manager import jvm_oom_preexec_fn, kill_tree

# The service can spend 30 seconds finishing a table and another 30 draining seats.
_CLEANUP_SECONDS = 90


@dataclass(frozen=True)
class Seat:
    name: str
    login: str
    endpoint: str = field(repr=False)


@dataclass(frozen=True)
class Game:
    game_id: str
    xmage_game_id: str
    seats: tuple[Seat, ...]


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
        if response.status_code == 202:
            raise TimeoutError(f"Game still running after {method} {path}")
        if response.status_code not in (200, 201):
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
        print(f"Watch game: {record['watchCommand']}", flush=True)
        return Game(record["gameId"], record["xmageGameId"], tuple(Seat(**seat) for seat in record["seats"]))

    def cancel(self, game: Game) -> None:
        record = self._request("DELETE", f"/games/{game.game_id}", _CLEANUP_SECONDS)
        if record["status"] not in ("cancelled", "completed"):
            raise RuntimeError(f"Game {game.game_id} {record['status']} during cancellation: {record['error']}")

    @contextmanager
    def play(self, request: dict) -> Iterator[Game]:
        """Publish the result only after release. Cancel before the caller joins any blocked player threads."""
        game = self.create(request)
        try:
            yield game
            timeout = request["timeoutSeconds"] + _CLEANUP_SECONDS
            result = self._request("GET", f"/games/{game.game_id}/await?timeout={timeout}", timeout + 5)
        except BaseException as primary:
            try:
                self.cancel(game)
            except (httpx2.HTTPError, RuntimeError, ValueError, KeyError) as cleanup:
                primary.add_note(f"Failed to cancel game {game.game_id}: {cleanup}")
            raise
        if result["status"] != "completed":
            raise RuntimeError(f"Game {game.game_id} {result['status']}: {result['error']}")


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
def start_game_service(
    project_root: Path, *, tables: int, agents_per_table: int, allowed_sets: str, run_dir: Path
) -> Iterator[GameService]:
    """Start the packaged service once and reap it even if readiness or shutdown fails."""
    run_dir.mkdir(mode=0o700, parents=True)
    print(f"Game service logs in {run_dir}", flush=True)
    jar = project_root / "Mage.GameService" / "target" / "mage-game-service.jar"
    command = [
        "java",
        f"-Dxmage.sets.allowed={allowed_sets}",
        "-jar",
        str(jar),
        str(run_dir / "service"),
        str(tables),
        str(agents_per_table),
    ]
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    with (run_dir / "service.log").open("wb") as log:
        proc = subprocess.Popen(
            command,
            cwd=project_root,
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
