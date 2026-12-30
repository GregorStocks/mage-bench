"""A worker owns its virtual display until the last client has exited."""

from io import BytesIO
from unittest.mock import MagicMock

import pytest

from tests import golden_helpers as golden


@pytest.fixture
def display(monkeypatch):
    monkeypatch.setattr(golden.sys, "platform", "linux")
    monkeypatch.setattr(golden.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(golden.select, "select", lambda *_args: ([1], [], []))
    popen = MagicMock()
    monkeypatch.setattr(golden.subprocess, "Popen", popen)
    process = popen.return_value.__enter__.return_value
    process.pid = 1234
    process.poll.return_value = None
    process.stdout = BytesIO(b"47\n")
    return process


def test_worker_uses_the_display_allocated_by_xvfb(display, monkeypatch) -> None:
    monkeypatch.setenv("DISPLAY", ":1")
    with golden.worker_client_env("gw1") as env:
        command = golden.subprocess.Popen.call_args.args[0]
        assert command[:3] == ["/usr/bin/Xvfb", "-displayfd", "1"]
        assert env["DISPLAY"] == ":47"
        assert golden.os.environ["DISPLAY"] == ":1"
        assert golden._observed_process_pids["gw1-display"] == display.pid
        display.terminate.assert_not_called()
    display.terminate.assert_called_once()
    display.wait.assert_called_once()
    assert "gw1-display" not in golden._observed_process_pids


def test_xvfb_startup_failure_still_reaps_process(display) -> None:
    display.stdout = BytesIO(b"")
    with pytest.raises(AssertionError, match="Invalid Xvfb display"), golden.worker_client_env("gw0"):
        pytest.fail("No display was reserved")
    display.terminate.assert_called_once()
    display.wait.assert_called_once()


def test_non_linux_clients_inherit_environment(monkeypatch) -> None:
    monkeypatch.setattr(golden.sys, "platform", "darwin")
    with golden.worker_client_env("master") as env:
        assert env == golden.os.environ


def test_linux_requires_xvfb(monkeypatch) -> None:
    monkeypatch.setattr(golden.sys, "platform", "linux")
    monkeypatch.setattr(golden.shutil, "which", lambda _name: None)
    with pytest.raises(AssertionError, match="Xvfb"), golden.worker_client_env("master"):
        pytest.fail("Missing Xvfb")
