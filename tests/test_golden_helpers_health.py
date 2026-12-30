"""Unit tests for HTTP-based spectator readiness and game-end detection."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from tests.golden_helpers import (
    SpectatorProcess,
    _wait_for_commands,
    _wait_for_health,
    read_health_port_file,
)


class _HealthHandler(BaseHTTPRequestHandler):
    """Mock observer health server for testing."""

    # Class-level configuration set by tests
    commands_ready_delay: float = 0
    lobby_ready_delay: float = 0
    fail_command: str | None = None
    requests: ClassVar[list[tuple[str, dict]]] = []

    def do_GET(self) -> None:
        if self.path.startswith("/wait-for-commands"):
            if self.commands_ready_delay > 0:
                time.sleep(self.commands_ready_delay)
            self._send_json(200, {"status": "ready"})
        elif self.path.startswith("/health"):
            if self.lobby_ready_delay > 0:
                time.sleep(self.lobby_ready_delay)
            self._send_json(200, {"status": "ready"})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append((self.path, body))
        if self.path == self.fail_command:
            self._send_json(502, {"error": "table unavailable"})
        else:
            self._send_json(200, {"tableId": "test-table-id"})

    def _send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        pass  # Suppress request logs during tests


@pytest.fixture
def mock_health_server():
    """Start a mock health server and yield its port."""
    # Reset delays
    _HealthHandler.commands_ready_delay = 0
    _HealthHandler.lobby_ready_delay = 0
    _HealthHandler.fail_command = None
    _HealthHandler.requests = []
    server = HTTPServer(("127.0.0.1", 0), _HealthHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield port, server
    server.shutdown()
    server.server_close()
    thread.join()


class TestWaitForHealth:
    def test_commands_ready_immediately(self, mock_health_server: tuple[int, HTTPServer]) -> None:
        port, _server = mock_health_server
        _wait_for_commands(port, timeout=5)

    def test_commands_ready_after_delay(self, mock_health_server: tuple[int, HTTPServer]) -> None:
        port, _server = mock_health_server
        _HealthHandler.commands_ready_delay = 0.3
        t0 = time.monotonic()
        _wait_for_commands(port, timeout=5)
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.2
        assert elapsed < 2.0

    def test_lobby_ready_immediately(self, mock_health_server: tuple[int, HTTPServer]) -> None:
        port, _server = mock_health_server
        _wait_for_health(port, timeout=5)

    def test_lobby_ready_after_delay(self, mock_health_server: tuple[int, HTTPServer]) -> None:
        port, _server = mock_health_server
        _HealthHandler.lobby_ready_delay = 0.3
        t0 = time.monotonic()
        _wait_for_health(port, timeout=5)
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.2
        assert elapsed < 2.0


def test_observer_commands_are_bound_to_case_and_table(mock_health_server, tmp_path: Path) -> None:
    port, _ = mock_health_server
    observer = SpectatorProcess(tmp_path / "log", health_port=port)
    table = observer.create_table(tmp_path, {"players": []}, "Alice")
    observer.start_match(tmp_path, table)
    observer.watch(tmp_path, table, "game")
    observer.wait_for_game_end(tmp_path, table)
    observer.finish_game(tmp_path, table)
    with pytest.raises(RuntimeError, match="Reused game"):
        observer.watch(tmp_path / "next", "next-table", "game")
    requests = _HealthHandler.requests
    assert [url for url, _ in requests] == [
        "/create-table",
        "/start-match",
        "/watch",
        "/wait-for-game-end",
        "/finish-game",
    ]
    assert all(body["gameDir"] == str(tmp_path) for _, body in requests)
    assert all(body["tableId"] == table for _, body in requests[1:])
    assert requests[2][1]["gameId"] == "game"


def test_observer_errors_fail_immediately(mock_health_server, tmp_path: Path) -> None:
    port, _ = mock_health_server
    observer = SpectatorProcess(tmp_path / "log", health_port=port)
    _HealthHandler.fail_command = "/watch"
    with pytest.raises(RuntimeError, match=r"watch failed.*502.*table unavailable"):
        observer.watch(tmp_path, "test-table-id", "game")
    with pytest.raises(RuntimeError, match="wrong table"):
        observer.finish_game(tmp_path, "stale-id")


class TestReadHealthPortFile:
    def test_reads_port_immediately(self, tmp_path: Path) -> None:
        port_file = tmp_path / "health_port"
        port_file.write_text("12345\n")
        assert read_health_port_file(port_file, timeout=1) == 12345

    def test_waits_for_file_creation(self, tmp_path: Path) -> None:
        port_file = tmp_path / "health_port"

        def write_later() -> None:
            time.sleep(0.3)
            port_file.write_text("54321\n")

        threading.Thread(target=write_later, daemon=True).start()
        t0 = time.monotonic()
        assert read_health_port_file(port_file, timeout=5) == 54321
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.2
        assert elapsed < 2.0

    def test_timeout_raises(self, tmp_path: Path) -> None:
        port_file = tmp_path / "health_port"
        with pytest.raises(RuntimeError, match="not written within"):
            read_health_port_file(port_file, timeout=0.3)
