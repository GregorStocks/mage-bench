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
from typing import assert_never

from magebench.common.llm_cost import DEFAULT_LLM_PROVIDER
from magebench.common.log import get_logger
from magebench.game.presets import BUILTIN_DECISION_SECONDS
from magebench.orchestration.config import (
    AgentPlayer,
    CliPlayer,
    ExternalPlayer,
    PilotPlayer,
    ReplayPlayer,
    SleepwalkerPlayer,
)
from magebench.orchestration.docker_seat import DockerSeat
from magebench.orchestration.game_service import Seat, SeatStatus
from magebench.pilot.bridge_transport import SEAT_ENDPOINT

logger = get_logger(__name__)

_INITIALIZE_SECONDS = 60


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
    if player.openrouter_provider is not None:
        args.extend(["--openrouter-provider", player.openrouter_provider])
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


@dataclass
class RunningPlayer:
    seat: Seat
    process: subprocess.Popen[bytes]
    decision_timeout: int
    status: SeatStatus = field(default_factory=lambda: SeatStatus("initializing"))
    since: float = field(default_factory=time.monotonic)
    sandbox: DockerSeat | None = field(default=None, repr=False)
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
        if self.sandbox is not None:
            self.sandbox.check()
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
        self._closed = True
        if self.sandbox is not None:
            self.sandbox.close()
            return
        # The session leader may already have exited while its CLI helpers remain.
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGTERM)
        with suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=3)
        with suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()


def launch(runner: PythonRunner, assignment: SeatAssignment, log_path: Path, *, decision_timeout: int) -> RunningPlayer:
    command = runner.prepare(assignment)
    logger.info("Player %s log: %s", assignment.seat.name, log_path)
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command.argv,
            cwd=command.cwd,
            start_new_session=True,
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
            sandbox = DockerSeat.launch(player, seat, game_dir)
            running = RunningPlayer(seat, sandbox.process, player.decision_timeout_seconds, sandbox=sandbox)
        else:
            if isinstance(player, PilotPlayer):
                label = "pilot"
                objective, pilot_args = _pilot_args(player, project_root)
                args = ["--game-dir", str(game_dir), *pilot_args]
                assignment = SeatAssignment(seat, objective, tuple(player.tools) if player.tools is not None else None)
            elif isinstance(player, CliPlayer):
                label = player.harness.name
                args = [
                    "--game-dir",
                    str(game_dir),
                    "--route",
                    player.route.name,
                    "--model",
                    player.route.model,
                    "--effort",
                    player.route.effort,
                    "--objective",
                    player.objective,
                    "--tools",
                    *player.tools,
                ]
                assignment = SeatAssignment(seat, player.objective, tuple(player.tools))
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
            running = launch(
                runner,
                assignment,
                game_dir / f"{player.name}_{label}.log",
                decision_timeout=player.decision_timeout_seconds
                if isinstance(player, CliPlayer)
                else BUILTIN_DECISION_SECONDS,
            )
        resources.callback(running.close)
        yield running
