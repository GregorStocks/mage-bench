"""Process and signal cleanup for the benchmark runner."""

import os
import signal
from unittest.mock import Mock

import pytest

import magebench.common.process_manager as process_manager
from magebench.common.process_manager import jvm_oom_preexec_fn, kill_tree, shutdown_on_signal


def test_termination_unwinds_and_restores_signal_handler():
    previous = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as raised, shutdown_on_signal():
        signal.raise_signal(signal.SIGTERM)
    assert raised.value.code == 128 + signal.SIGTERM
    assert signal.getsignal(signal.SIGTERM) == previous


def test_jvm_oom_preexec_fn_linux(monkeypatch: pytest.MonkeyPatch):
    """Linux JVM launches should get a preexec hook that raises oom_score_adj."""
    calls: list[int] = []
    monkeypatch.setattr(process_manager.sys, "platform", "linux")
    monkeypatch.setattr(process_manager, "_write_oom_score_adj", calls.append)

    preexec_fn = jvm_oom_preexec_fn()

    assert preexec_fn is not None
    preexec_fn()
    assert calls == [1000]


def test_jvm_oom_preexec_fn_non_linux(monkeypatch: pytest.MonkeyPatch):
    """Non-Linux platforms should not get Linux-specific subprocess hooks."""
    monkeypatch.setattr(process_manager.sys, "platform", "darwin")
    assert jvm_oom_preexec_fn() is None


def test_kill_tree_terminates_only_tracked_descendants(monkeypatch: pytest.MonkeyPatch):
    """kill_tree should terminate the target tree without sending process-group signals."""
    parent = Mock()
    child_one = Mock()
    child_two = Mock()
    parent.children.return_value = [child_one, child_two]

    killpg = Mock(side_effect=AssertionError("killpg should not be used"))
    wait_procs = Mock(return_value=([], []))
    target_pid = 1234

    def fake_process(pid: int) -> Mock:
        assert pid == target_pid
        return parent

    monkeypatch.setattr(os, "killpg", killpg, raising=False)
    monkeypatch.setattr(process_manager.psutil, "Process", fake_process)
    monkeypatch.setattr(process_manager.psutil, "wait_procs", wait_procs)

    kill_tree(target_pid)

    parent.children.assert_called_once_with(recursive=True)
    child_one.terminate.assert_called_once_with()
    child_two.terminate.assert_called_once_with()
    parent.terminate.assert_called_once_with()
    wait_procs.assert_called_once_with([child_one, child_two, parent], timeout=3)
    killpg.assert_not_called()


def test_kill_tree_force_kills_remaining_processes(monkeypatch: pytest.MonkeyPatch):
    """kill_tree should escalate to SIGKILL for descendants that ignore terminate()."""
    parent = Mock()
    child = Mock()
    parent.children.return_value = [child]
    target_pid = 5678

    def fake_process(pid: int) -> Mock:
        assert pid == target_pid
        return parent

    monkeypatch.setattr(process_manager.psutil, "Process", fake_process)
    monkeypatch.setattr(
        process_manager.psutil,
        "wait_procs",
        Mock(return_value=([], [child, parent])),
    )

    kill_tree(target_pid)

    child.kill.assert_called_once_with()
    parent.kill.assert_called_once_with()
