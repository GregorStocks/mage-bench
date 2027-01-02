"""The Python controller owns a single authenticated local game service."""

from __future__ import annotations

import fcntl
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import httpx2
import pytest

from magebench.orchestration import game_service
from magebench.orchestration.game_service import GameService, start_game_service
from tests import conftest


@pytest.fixture
def process(tmp_path, monkeypatch):
    proc = Mock(pid=42)
    proc.poll.return_value = None
    proc.wait.return_value = 0
    popen = Mock(return_value=proc)
    kill = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(game_service, "kill_tree", kill)
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    package = tmp_path / "Mage.GameService" / "target"
    (package / "lib").mkdir(parents=True)
    (package / "mage-game-service.jar").write_bytes(b"launcher")
    (package / "lib/server.jar").write_bytes(b"server")
    runtime = tmp_path / "run"
    service = start_game_service(tmp_path, tables=2, agents_per_table=2, allowed_sets="M10,KLD", run_dir=runtime)
    return service, proc, popen, kill, runtime


def test_controller_waits_for_publication_and_reaps_service(process, monkeypatch):
    service, proc, popen, kill, runtime = process
    request = Mock(return_value=httpx2.Response(200, json={"status": "stopped"}))
    monkeypatch.setattr(httpx2, "request", request)

    def publish(_seconds):
        assert proc.poll.called
        root = runtime / "service"
        root.mkdir()
        (root / "service.json").write_text(json.dumps({"url": "http://127.0.0.1:8000", "token": "private"}))

    monkeypatch.setattr(game_service.time, "sleep", publish)
    proc.poll.side_effect = [None, 0]
    with service as endpoint:
        assert endpoint.pid == proc.pid
        assert "private" not in repr(endpoint)
        command = popen.call_args.args[0]
        jar = Path(command[command.index("-jar") + 1])
        assert jar.is_relative_to(runtime)
        with (runtime.parent / "tmp/mvn.lock").open("a") as build:
            fcntl.flock(build, fcntl.LOCK_EX | fcntl.LOCK_NB)
            target = runtime.parent / "Mage.GameService/target"
            (target / jar.name).unlink()
            (target / "lib/server.jar").write_bytes(b"rebuilt")
        assert jar.read_bytes() == b"launcher"
        assert (jar.parent / "lib/server.jar").read_bytes() == b"server"
        assert command[-3:] == [str(runtime / "service"), "2", "2"]
        assert "-Dxmage.sets.allowed=M10,KLD" in command
        assert not {"DISPLAY", "WAYLAND_DISPLAY"}.intersection(popen.call_args.kwargs["env"])
        request.assert_not_called()

    assert not jar.parent.exists()
    assert request.call_args.args == ("POST", "http://127.0.0.1:8000/shutdown")
    assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer private"
    proc.wait.assert_called_once()
    kill.assert_not_called()


def test_startup_crash_reports_log_and_never_restarts(process):
    service, proc, popen, kill, _runtime = process
    proc.poll.return_value = proc.returncode = 7
    with pytest.raises(RuntimeError, match=r"exited 7.*service.log"), service:
        pytest.fail("service started")
    popen.assert_called_once()
    assert not list(_runtime.glob("runtime-*"))
    kill.assert_not_called()


def test_unpublished_service_times_out_and_reaps_tree(process, monkeypatch):
    service, proc, _popen, kill, _runtime = process
    clock = Mock(side_effect=[1, 1000])
    monkeypatch.setattr(game_service.time, "monotonic", clock)
    with pytest.raises(TimeoutError, match="did not start"), service:
        pytest.fail("service started")
    kill.assert_called_once_with(proc.pid)
    proc.wait.assert_called_once()


def test_hung_shutdown_fails_and_reaps_tree(process, monkeypatch):
    service, proc, _popen, kill, _runtime = process
    endpoint = GameService(proc.pid, "http://127.0.0.1:8000", "private")
    monkeypatch.setattr(game_service, "_wait_for_service", Mock(return_value=endpoint))
    monkeypatch.setattr(httpx2, "request", Mock(return_value=httpx2.Response(200, json={"status": "stopped"})))
    proc.wait.side_effect = [subprocess.TimeoutExpired("java", 40), -9]
    with pytest.raises(subprocess.TimeoutExpired), service:
        pass
    kill.assert_called_once_with(proc.pid)
    assert proc.wait.call_count == 2


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (409, {"error": "No free table"}, "409.*No free table"),
        (400, {"error": "Directory exists"}, "400.*Directory exists"),
        (201, {"gameId": "a", "status": "failed", "error": "bad deck"}, "failed during startup.*bad deck"),
    ],
)
def test_rejected_game_never_starts_replay(monkeypatch, status, body, message):
    service = GameService(123, "http://127.0.0.1:8000", "private")
    request = Mock(return_value=httpx2.Response(status, json=body))
    monkeypatch.setattr(httpx2, "request", request)
    with pytest.raises(RuntimeError, match=message), service.play({"timeoutSeconds": 10}):
        pytest.fail("replay started")
    request.assert_called_once()


def test_await_timeout_cancels_game_before_raising(monkeypatch):
    service = GameService(123, "http://127.0.0.1:8000", "private")
    request = Mock(
        side_effect=[
            httpx2.Response(
                201,
                json={
                    "gameId": "a",
                    "xmageGameId": "b",
                    "status": "running",
                    "seats": [],
                    "watchCommand": "uv run mage-watch /run a",
                },
            ),
            httpx2.Response(202, json={"status": "running"}),
            httpx2.Response(200, json={"status": "cancelled"}),
        ]
    )
    monkeypatch.setattr(httpx2, "request", request)
    with pytest.raises(TimeoutError, match="still running"), service.play({"timeoutSeconds": 10}):
        pass
    assert request.call_args.args == ("DELETE", f"{service.url}/games/a")
    assert request.call_count == 3


@pytest.mark.parametrize("workers", [0, 2])
def test_workers_share_the_controller_service(monkeypatch, workers):
    events = []

    @contextmanager
    def start(_root: Path, *, tables, **_kwargs):
        events.append(("start", tables))
        yield GameService(42, "http://127.0.0.1:8000", "private")
        events.append(("stop", tables))

    monkeypatch.setenv("GOLDEN_INTEGRATION", "1")
    monkeypatch.setattr(conftest, "start_game_service", start)
    monkeypatch.setattr(conftest, "record_rss_snapshot", Mock())
    config = Mock(spec=["option", "stash", "add_cleanup"])
    config.option.collectonly = False
    config.option.tx = ["popen"] * workers
    config.stash = pytest.Stash()
    conftest.pytest_sessionstart(Mock(config=config))
    for _ in range(workers):
        node = Mock(config=config, workerinput={})
        conftest.pytest_configure_node(node)
        worker = Mock(workerinput=node.workerinput, stash=pytest.Stash())
        worker.option.collectonly = False
        conftest.pytest_sessionstart(Mock(config=worker))
        assert worker.stash[conftest._GAME_SERVICE] == config.stash[conftest._GAME_SERVICE]
        worker.add_cleanup.assert_not_called()
    config.add_cleanup.call_args.args[0]()
    assert events == [("start", max(1, workers)), ("stop", max(1, workers))]


def test_shared_maven_lock_spans_the_whole_copy(process, monkeypatch):
    service, _proc, popen, _kill, runtime = process

    def read_dependency(*_args):
        with (runtime.parent / "tmp/mvn.lock").open("a") as build, pytest.raises(BlockingIOError):
            fcntl.flock(build, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise OSError("failed to copy dependency")

    monkeypatch.setattr(game_service.shutil, "copytree", read_dependency)
    with pytest.raises(OSError, match="failed to copy dependency"), service:
        pytest.fail("service started with a partial package")
    assert not list(runtime.glob("runtime-*"))
    popen.assert_not_called()
