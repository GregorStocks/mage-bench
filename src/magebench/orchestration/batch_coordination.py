"""Schedule independent games on the shared service and finalize closed logs."""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import httpx2

from magebench.common.log import get_logger
from magebench.game.export_game import read_game_winner, verify_cpu_engines
from magebench.game.game_log import merge_game_log
from magebench.orchestration.config import Config
from magebench.orchestration.game_finalization import (
    GameCosts,
    print_game_summary,
    run_git,
    write_error_log,
    write_game_meta,
)
from magebench.orchestration.game_processes import RunningPlayer, start_player
from magebench.orchestration.game_service import Game, GameService
from magebench.orchestration.post_game_analysis import AnnotationFailure, export_and_analyze

logger = get_logger(__name__)
MAX_TABLES = 10


@dataclass
class GameSession:
    """One requested game. The original index survives failures and out-of-order completion."""

    index: int
    game_dir: Path
    config: Config
    game_id: str | None = None
    completed: bool = False
    winner: str | None = None
    failure: str | None = None

    def fail(self, reason: str) -> None:
        self.failure = reason
        logger.error("%s: %s", self.game_dir.name, reason)


def _write_manifest(session: GameSession, game: Game, project_root: Path) -> None:
    config = session.config
    assert config.config_file is not None
    manifest: dict = {
        "timestamp": config.timestamp,
        "branch": run_git("rev-parse --abbrev-ref HEAD", project_root),
        "commit": run_git("rev-parse HEAD", project_root),
        "commit_log": run_git("log --oneline -10", project_root).splitlines(),
        "command": sys.argv,
        "config_file": str(config.config_file),
        "game_id": game.game_id,
        "xmage_game_id": game.xmage_game_id,
        "seats": [seat.name for seat in game.seats],
    }
    if config.num_games > 1:
        manifest["game_index"] = session.index + 1
        manifest["num_games"] = config.num_games
    (session.game_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    shutil.copy2(config.config_file, session.game_dir / "config.json")
    write_game_meta(session.game_dir, config, project_root)


def _play_game(session: GameSession, service: GameService, project_root: Path, stop: threading.Event) -> None:
    players: list[RunningPlayer] = []

    def check() -> None:
        if stop.is_set():
            raise InterruptedError("Run interrupted")
        for runner in players:
            runner.check()

    try:
        check()
        logger.info("Game logs: %s", session.game_dir)
        request = session.config.game_request(project_root, session.game_dir)
        with ExitStack() as cleanup:
            # Java creates the directory exclusively and returns only after all seats are ready.
            with service.play(request, check_players=check) as game:
                session.game_id = game.game_id
                _write_manifest(session, game, project_root)
                seats = {seat.name: seat for seat in game.seats}
                if len(seats) != len(game.seats) or set(seats) != {p.name for p in session.config.agents}:
                    raise RuntimeError(f"Unexpected service seats: {list(seats)}")
                for player in session.config.agents:
                    context = start_player(player, seats[player.name], project_root, session.game_dir)
                    players.append(cleanup.enter_context(context))

            # /await closes the server and observer files. The agent can still be
            # writing its last inference, tool result and cost when that happens.
            deadline = time.monotonic() + 150
            for runner in players:
                runner.drain(deadline)
        verify_cpu_engines(session.game_dir, {p.name: p.ai for p in session.config.cpu_players})
        winner = read_game_winner(session.game_dir)
        if winner != game.winner or (winner is not None and winner not in {p.name for p, _ in session.config.players}):
            raise RuntimeError(f"Invalid winner: service reported {game.winner!r}, server log reported {winner!r}")
        session.winner = winner
        session.completed = True
    except (OSError, RuntimeError, ValueError, AssertionError, KeyError, httpx2.HTTPError) as exc:
        session.fail("".join(traceback.format_exception_only(exc)).strip())


def play_games(sessions: list[GameSession], service: GameService, project_root: Path) -> None:
    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=min(len(sessions), MAX_TABLES)) as pool:
        try:
            # Keep the full input order for exports and tournament seed mapping.
            games = [pool.submit(_play_game, session, service, project_root, stop) for session in sessions]
            for future in as_completed(games):
                future.result()
        except BaseException:
            stop.set()
            raise


def finalize_game(
    session: GameSession,
    project_root: Path,
    *,
    deferred_failures: list[AnnotationFailure],
) -> tuple[GameCosts, float]:
    """Finalize only games that completed and drained successfully."""
    assert session.completed and session.failure is None, f"Cannot finalize {session.game_dir}"
    write_error_log(session.game_dir)
    merge_game_log(session.game_dir)
    logger.info("Merged game log: %s", session.game_dir / "game.jsonl")
    costs = print_game_summary(session.game_dir, session.winner, session.config)
    if session.config.skip_post_game_prompts:
        return costs, 0.0
    return costs, export_and_analyze(session.game_dir, project_root, deferred_failures=deferred_failures)
