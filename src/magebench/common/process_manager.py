"""Process lifecycle management with signal handling."""

import signal
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType

import psutil

_PREFER_OOM_KILL_SCORE_ADJ = 1000


def _write_oom_score_adj(score_adj: int) -> None:
    """Set the current process's Linux OOM score adjustment."""
    assert -1000 <= score_adj <= 1000, f"oom_score_adj out of range: {score_adj}"
    with open("/proc/self/oom_score_adj", "w", encoding="ascii") as fh:
        fh.write(f"{score_adj}\n")


def jvm_oom_preexec_fn() -> Callable[[], object] | None:
    """Return a Linux ``preexec_fn`` that biases OOM kills toward launched JVMs."""
    if sys.platform != "linux":
        return None

    def _preexec() -> None:
        _write_oom_score_adj(_PREFER_OOM_KILL_SCORE_ADJ)

    return _preexec


def kill_tree(pid: int) -> None:
    """Kill a process and its descendant tree without touching peer processes."""
    try:
        parent = psutil.Process(pid)

        children = parent.children(recursive=True)

        # Terminate children first, then parent
        for child in children:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass

        try:
            parent.terminate()
        except psutil.NoSuchProcess:
            pass

        # Wait briefly then force kill if needed
        _gone, alive = psutil.wait_procs([*children, parent], timeout=3)
        for p in alive:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
    except psutil.NoSuchProcess:
        pass


@contextmanager
def shutdown_on_signal() -> Iterator[None]:
    """Unwind game and process contexts on terminal hangup or termination."""
    if threading.current_thread() is not threading.main_thread():
        # A library caller on a worker thread does not own process signals.
        yield
        return

    def terminate(signum: int, _frame: FrameType | None) -> None:
        raise SystemExit(128 + signum)

    signals = [signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        signals.append(signal.SIGHUP)
    previous = {sig: signal.signal(sig, terminate) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
