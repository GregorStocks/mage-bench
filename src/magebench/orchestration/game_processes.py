"""Run and supervise one competitor per Java-owned game seat."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, assert_never

from magebench.common.llm_cost import DEFAULT_LLM_PROVIDER
from magebench.common.log import get_logger
from magebench.game.agent_trace import external_trace
from magebench.orchestration.config import AgentPlayer, ExternalPlayer, PilotPlayer, ReplayPlayer, SleepwalkerPlayer
from magebench.orchestration.game_service import Seat, SeatStatus
from magebench.pilot.bridge_transport import SEAT_ENDPOINT

logger = get_logger(__name__)

_INITIALIZE_SECONDS = 60
# A pilot decision can include several requests and provider retries.
_BUILTIN_DECISION_SECONDS = 600


def _pilot_args(player: PilotPlayer, project_root: Path) -> tuple[str, list[str]]:
    assert player.model and player.deck, f"Pilot {player.name} needs a model and deck"
    args = ["--deck", str(project_root / player.deck), "--model", player.model]
    if player.provider != DEFAULT_LLM_PROVIDER:
        args.extend(["--provider", player.provider])

    assert player.system_prompt, f"Pilot player {player.name} has no system_prompt (check preset)"
    effective_prompt = player.system_prompt
    if player.prompt_suffix:
        effective_prompt += (
            "\n\n## Chat Personality\n"
            "You have a chat personality described below. Use it to flavor your "
            "narration and trash-talk — be expressive, have fun with it, and "
            "react to your opponent's chat messages in character. But your actual "
            "gameplay decisions (card choices, attacks, blocks, targets, sequencing) "
            "must always be based on optimal Magic strategy. Never let the persona "
            "influence which play you choose.\n\n" + player.prompt_suffix
        )
    if player.reasoning_effort:
        args.extend(["--reasoning-effort", player.reasoning_effort])
    if player.ignore_providers:
        args.extend(["--ignore-providers", ",".join(player.ignore_providers)])
    if player.provider_order:
        args.extend(["--provider-order", ",".join(player.provider_order)])
    if player.cache_control:
        args.extend(["--cache-control", json.dumps(player.cache_control)])
    return effective_prompt, args


@dataclass(frozen=True)
class SeatAssignment:
    """Everything an adapter needs from one table. No operator or other seat credentials."""

    seat: Seat
    objective: str
    tools: tuple[str, ...] | None


@dataclass(frozen=True)
class Command:
    argv: list[str]
    cwd: Path
    env: dict[str, str] = field(repr=False)
    pass_fds: tuple[int, ...] = ()


class Runner(Protocol):
    """An adapter prepares a competitor. The supervisor owns its process lifetime."""

    def prepare(self, assignment: SeatAssignment) -> Command: ...


@dataclass(frozen=True)
class PythonRunner:
    module: str
    args: list[str]
    project_root: Path

    def prepare(self, assignment: SeatAssignment) -> Command:
        argv = [sys.executable, "-m", f"magebench.pilot.{self.module}", "--username", assignment.seat.name, *self.args]
        if self.module == "pilot":
            argv.extend(["--system-prompt", assignment.objective])
            if assignment.tools is not None:
                argv.extend(["--tools", ",".join(assignment.tools)])
        return Command(argv, self.project_root, {**os.environ, "PYTHONUNBUFFERED": "1"})


@dataclass(frozen=True)
class ExternalRunner:
    """Run an explicit argv in a private working directory without inheriting provider credentials."""

    command: list[str]
    directory: Path
    trace_fd: int

    def prepare(self, assignment: SeatAssignment) -> Command:
        if not assignment.tools:
            raise ValueError("An external player requires explicit game tools")
        return Command(
            self.command,
            self.directory,
            {
                "PATH": os.environ["PATH"],
                "HOME": str(self.directory),
                "MAGEBENCH_PLAYER_NAME": assignment.seat.name,
                "MAGEBENCH_GAME_OBJECTIVE": assignment.objective,
                "MAGEBENCH_GAME_TOOLS": json.dumps(assignment.tools),
                "MAGEBENCH_TRACE_FD": str(self.trace_fd),
            },
            pass_fds=(self.trace_fd,),
        )


@dataclass
class RunningPlayer:
    seat: Seat
    process: subprocess.Popen[bytes]
    decision_timeout: int
    status: SeatStatus = field(default_factory=lambda: SeatStatus("initializing"))
    since: float = field(default_factory=time.monotonic)
    _closed: bool = field(init=False, default=False)

    def _check_exit(self, code: int) -> None:
        # An eliminated competitor can leave long before the rest of the table.
        # Stop its helpers now, and never signal a reused group ID at game end.
        self.close()
        if code != 0:
            raise RuntimeError(f"Player {self.seat.name} exited with code {code}")

    def check(self) -> None:
        if self._closed:
            return
        code = self.process.poll()
        if code is not None:
            self._check_exit(code)
        if self.status.phase == "finished":
            return
        status = self.seat.status()
        if code == 0 and status.phase != "finished":
            raise RuntimeError(f"Player {self.seat.name} exited before seat completion ({status.phase})")
        now = time.monotonic()
        if status != self.status:
            self.status, self.since = status, now
        # A pass or choose call may stay blocked on another player indefinitely.
        # Repeated reads and rejected actions do not start another decision.
        elapsed = now - self.since
        if status.phase == "initializing" and elapsed >= _INITIALIZE_SECONDS:
            raise TimeoutError(f"Player {self.seat.name} did not initialize MCP within {_INITIALIZE_SECONDS}s")
        if status.phase == "deciding" and elapsed >= self.decision_timeout:
            raise TimeoutError(
                f"Player {self.seat.name} stalled on decision {status.decision} for {self.decision_timeout}s"
            )

    def drain(self, deadline: float) -> None:
        if self._closed:
            return
        try:
            code = self.process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"Player {self.seat.name} did not exit after the game ended") from exc
        self._check_exit(code)

    def close(self) -> None:
        if self._closed:
            return
        # The session leader may already have exited while its CLI helpers remain.
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGTERM)
        with suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=3)
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()
        self._closed = True


def launch(runner: Runner, assignment: SeatAssignment, log_path: Path, *, decision_timeout: int) -> RunningPlayer:
    command = runner.prepare(assignment)
    logger.info("Player %s log: %s", assignment.seat.name, log_path)
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command.argv,
            cwd=command.cwd,
            start_new_session=True,
            pass_fds=command.pass_fds,
            env={**command.env, SEAT_ENDPOINT: assignment.seat.endpoint},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return RunningPlayer(assignment.seat, process, decision_timeout)


@contextmanager
def start_player(player: AgentPlayer, seat: Seat, project_root: Path, game_dir: Path) -> Iterator[RunningPlayer]:
    if player.name != seat.name:
        raise ValueError(f"Player {player.name} cannot use seat {seat.name}")
    with ExitStack() as resources:
        if isinstance(player, ExternalPlayer):
            home = resources.enter_context(TemporaryDirectory(prefix="magebench-seat-"))
            trace_fd = resources.enter_context(external_trace(game_dir, seat.name, seat.endpoint))
            runner: Runner = ExternalRunner(player.command, Path(home), trace_fd)
            assignment = SeatAssignment(seat, player.objective, tuple(player.tools))
            label = "external"
            timeout = player.decision_timeout_seconds
        else:
            if isinstance(player, PilotPlayer):
                label = "pilot"
                objective, pilot_args = _pilot_args(player, project_root)
                args = ["--game-dir", str(game_dir), *pilot_args]
                assignment = SeatAssignment(seat, objective, tuple(player.tools) if player.tools is not None else None)
            elif isinstance(player, ReplayPlayer):
                label = "replay"
                assert player.script, f"Replay player {player.name} needs a script"
                args = ["--game-dir", str(game_dir), "--script", str(project_root / player.script)]
                assignment = SeatAssignment(seat, "Play the supplied replay script.", None)
            elif isinstance(player, SleepwalkerPlayer):
                label = "sleepwalker"
                args = []
                assignment = SeatAssignment(seat, "Pass priority and answer required prompts.", None)
            else:
                assert_never(player)
            runner = PythonRunner(label, args, project_root)
            timeout = _BUILTIN_DECISION_SECONDS

        running = launch(runner, assignment, game_dir / f"{player.name}_{label}.log", decision_timeout=timeout)
        resources.callback(running.close)
        yield running
