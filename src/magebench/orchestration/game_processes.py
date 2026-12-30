"""Launch Python competitors on the player URLs assigned by the Java service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from magebench.common.llm_cost import DEFAULT_LLM_PROVIDER
from magebench.common.log import get_logger
from magebench.common.process_manager import kill_tree
from magebench.orchestration.config import AgentPlayer, PilotPlayer, ReplayPlayer
from magebench.orchestration.game_service import Seat
from magebench.pilot.bridge_transport import SEAT_ENDPOINT

logger = get_logger(__name__)


def _pilot_args(player: PilotPlayer, project_root: Path) -> list[str]:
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
    args.extend(["--system-prompt", effective_prompt])
    if player.reasoning_effort:
        args.extend(["--reasoning-effort", player.reasoning_effort])
    if player.tools is not None:
        args.extend(["--tools", ",".join(player.tools)])
    if player.ignore_providers:
        args.extend(["--ignore-providers", ",".join(player.ignore_providers)])
    if player.provider_order:
        args.extend(["--provider-order", ",".join(player.provider_order)])
    if player.cache_control:
        args.extend(["--cache-control", json.dumps(player.cache_control)])
    return args


def start_player(player: AgentPlayer, seat: Seat, project_root: Path, game_dir: Path) -> subprocess.Popen[bytes]:
    """Give the subprocess only its seat URL, without putting it in argv or logs."""
    args = ["--username", player.name]
    if isinstance(player, PilotPlayer):
        module = "pilot"
        args.extend(["--game-dir", str(game_dir), *_pilot_args(player, project_root)])
    elif isinstance(player, ReplayPlayer):
        module = "replay"
        assert player.script, f"Replay player {player.name} needs a script"
        args.extend(["--game-dir", str(game_dir), "--script", str(project_root / player.script)])
    else:
        module = "sleepwalker"
    log_path = game_dir / f"{player.name}_{module}.log"
    logger.info("%s log: %s", module, log_path)
    with log_path.open("wb") as log:
        return subprocess.Popen(
            [sys.executable, "-m", f"magebench.pilot.{module}", *args],
            cwd=project_root,
            start_new_session=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1", SEAT_ENDPOINT: seat.endpoint},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def check_players(players: dict[str, subprocess.Popen[bytes]]) -> None:
    for name, proc in players.items():
        code = proc.poll()
        if code is not None and code != 0:
            raise RuntimeError(f"Player {name} exited with code {code}")


def drain_players(players: dict[str, subprocess.Popen[bytes]]) -> None:
    """Allow a final inference and pending tool calls to finish writing traces."""
    deadline = time.monotonic() + 150
    for name, proc in players.items():
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"Player {name} did not exit after the game ended") from exc
    check_players(players)


def stop_players(players: dict[str, subprocess.Popen[bytes]]) -> None:
    """Reap every competitor on a cancelled table before releasing its logs."""
    for proc in players.values():
        if proc.poll() is None:
            kill_tree(proc.pid)
            proc.wait()
