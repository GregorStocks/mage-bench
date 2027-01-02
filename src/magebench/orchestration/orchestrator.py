"""Main orchestrator for game lifecycle management."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
from openai import OpenAIError

from magebench.common.llm_cost import DEFAULT_LLM_PROVIDER, required_api_key_env
from magebench.common.log import get_logger, setup_logging
from magebench.common.process_manager import shutdown_on_signal
from magebench.leaderboard.website_data import generate_all_website_data
from magebench.orchestration.batch_coordination import MAX_TABLES, GameSession, finalize_game, play_games
from magebench.orchestration.config import Config
from magebench.orchestration.deck_choice import resolve_choice_decks
from magebench.orchestration.game_finalization import GameCosts, print_run_cost_summary, run_git
from magebench.orchestration.game_service import GameService, start_game_service
from magebench.orchestration.post_game_analysis import AnnotationFailure, resolve_annotation_failures

logger = get_logger(__name__)
_LOG_TIMESTAMP_TZ = ZoneInfo("America/Los_Angeles")


def _missing_llm_api_keys(config: Config) -> list[str]:
    """Return validation errors for LLM players missing required API keys."""
    errors: list[str] = []
    for player in config.pilot_players:
        configured_provider = player.provider
        provider = configured_provider or DEFAULT_LLM_PROVIDER
        try:
            key_env = required_api_key_env(configured_provider)
        except ValueError as exc:
            errors.append(f"{player.name} ({provider}): {exc}")
            continue
        api_key = os.environ.get(key_env)
        if not api_key or not api_key.strip():
            errors.append(f"{player.name} ({provider}) is missing the required API key")
    return errors


def parse_args() -> Config:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description="XMage AI Puppeteer")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--config", type=Path, help="Path to player config JSON")
    source.add_argument(
        "--batch-config-manifest",
        type=Path,
        help="Path to a JSON array of per-game config files",
    )
    parser.add_argument(
        "--games",
        type=int,
        default=1,
        help="Number of parallel games on the same server (default: 1)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable DEBUG-level logging (verbose MCP details, process management)",
    )
    parser.add_argument(
        "--skip-compile",
        action="store_true",
        help="Skip compilation (caller already compiled)",
    )
    args = parser.parse_args()
    if args.games < 1:
        parser.error("--games must be positive")

    batch_config_files: list[Path] = []
    config_file = args.config
    num_games = args.games
    if args.batch_config_manifest:
        manifest = json.loads(args.batch_config_manifest.read_text())
        assert isinstance(manifest, list) and manifest, (
            f"Batch config manifest must be a non-empty JSON array: {args.batch_config_manifest}"
        )
        for index, item in enumerate(manifest):
            assert isinstance(item, str) and item, (
                f"Batch config manifest entry {index} must be a non-empty string path"
            )
            path = Path(item)
            batch_config_files.append(path)
        config_file = batch_config_files[0]
        if args.games != 1:
            assert args.games == len(batch_config_files), (
                f"--games ({args.games}) must match batch config count ({len(batch_config_files)})"
            )
        num_games = len(batch_config_files)

    return Config(
        config_file=config_file,
        batch_config_files=batch_config_files,
        num_games=num_games,
        debug=args.debug,
        skip_compile=args.skip_compile,
    )


def _check_regular_season_block(project_root: Path) -> str | None:
    """Return an error message if regular-season games should be blocked."""
    season_file = project_root / "data" / "season.json"
    if not season_file.exists():
        return None
    season_data = json.loads(season_file.read_text())
    phase = season_data.get("phase")
    if phase == "regular-season":
        return None
    season_num = season_data.get("current_season", "?")
    if phase == "tournament":
        return (
            f"Season {season_num} is in the tournament phase! Regular-season games are not allowed during tournaments."
        )
    if phase == "between-seasons":
        return (
            f"Season {season_num} has crowned a champion. "
            "Regular-season games remain blocked until the next season starts."
        )
    return f"Season {season_num} is in phase '{phase}'. Regular-season games are only allowed during regular season."


@dataclass
class OrchestratorRunResult:
    """One entry per request, including games that failed to launch."""

    sessions: list[GameSession]
    exit_code: int = 0
    game_costs: dict[int, GameCosts] = field(default_factory=dict)
    blunder_costs: dict[int, float] = field(default_factory=dict)

    @property
    def requested(self) -> int:
        return len(self.sessions)

    @property
    def launched(self) -> int:
        return sum(s.game_id is not None for s in self.sessions)

    @property
    def completed(self) -> int:
        return sum(s.completed and s.failure is None for s in self.sessions)

    @property
    def failures(self) -> dict[int, str]:
        return {s.index: s.failure for s in self.sessions if s.failure is not None}


@contextmanager
def benchmark_service(
    project_root: Path, config: Config, *, tables: int, agents_per_table: int
) -> Iterator[GameService]:
    """Build and start one headless service per command, including best-of-N series."""
    if not config.skip_compile:
        subprocess.run(["make", "build-game-service"], cwd=project_root, check=True)
    stamp = datetime.now(_LOG_TIMESTAMP_TZ).strftime("%Y%m%d_%H%M%S_%f")
    with (
        shutdown_on_signal(),
        start_game_service(
            project_root,
            tables=min(tables, MAX_TABLES),
            agents_per_table=agents_per_table,
            run_dir=(project_root / config.log_dir / f"run_{stamp}").resolve(),
        ) as service,
    ):
        yield service


def _schedule(config: Config, project_root: Path) -> list[GameSession]:
    assert config.config_file is not None, "No game config supplied"
    assert config.num_games > 0, "At least one game required"
    paths = config.batch_config_files if config.batch_config_files else [config.config_file] * config.num_games
    assert len(paths) == config.num_games, "Game count must match the manifest"
    config.timestamp = datetime.now(_LOG_TIMESTAMP_TZ).strftime("%Y%m%d_%H%M%S")
    log_dir = (project_root / config.log_dir).resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    matchups: list[tuple[str, ...]] = []
    formats: list[str] = []
    sessions = []
    for index, path in enumerate(paths):
        game = config.new_game_config(path)
        suffix = f"_g{index + 1}" if config.num_games > 1 else ""
        if config.series_game_number is not None:
            assert config.num_games == 1 and config.series_game_number > 0, "Expected one numbered game"
            suffix = f"_g{config.series_game_number}"
        session = GameSession(index, log_dir / f"game_{config.timestamp}{suffix}", game)
        sessions.append(session)
        try:
            game.load_config(cross_game_round_robin=matchups, cross_game_format_picks=formats)
            if not game.skip_post_game_prompts and not game.tournament_game:
                block = _check_regular_season_block(project_root)
                if block:
                    raise ValueError(block)
            missing = _missing_llm_api_keys(game)
            if missing:
                raise ValueError(", ".join(missing))
            resolve_choice_decks(game.pilot_players, project_root, game.deck_type)
            game.resolve_random_decks(project_root)
        except (OSError, ValueError, RuntimeError, AssertionError, KeyError, OpenAIError) as exc:
            session.fail(f"Setup failed: {exc}")
    return sessions


def _update_log_links(config: Config, project_root: Path, game_dir: Path) -> None:
    branch = run_git("rev-parse --abbrev-ref HEAD", project_root)
    names = [f"last-branch-{branch.replace('/', '-')}"]
    if not config.batch_config_files:
        names.append(f"last-{config.run_tag}")
    for name in names:
        link = game_dir.parent / name
        link.unlink(missing_ok=True)
        link.symlink_to(game_dir.name)


def run_orchestrator(
    config: Config, project_root: Path | None = None, *, service: GameService | None = None
) -> OrchestratorRunResult:
    """Play a batch on a new service or the tournament's existing service."""
    if project_root is None:
        project_root = Path.cwd().resolve()
    sessions = _schedule(config, project_root)
    result = OrchestratorRunResult(sessions)
    pending = [s for s in sessions if s.failure is None]
    if pending:
        runtime = (
            benchmark_service(
                project_root, config, tables=len(pending), agents_per_table=max(len(s.config.agents) for s in pending)
            )
            if service is None
            else nullcontext(service)
        )
        try:
            with runtime as active_service:
                play_games(pending, active_service, project_root)
        except (OSError, RuntimeError, subprocess.SubprocessError, httpx2.HTTPError) as exc:
            for session in pending:
                if session.failure is None:
                    session.fail(f"Service failed: {exc}")

    launched = [s for s in sessions if s.game_id is not None]
    if launched:
        _update_log_links(config, project_root, launched[-1].game_dir)

    deferred: list[AnnotationFailure] = []
    finalized = []
    for session in sessions:
        if session.failure is not None:
            continue
        try:
            result.game_costs[session.index], result.blunder_costs[session.index] = finalize_game(
                session, project_root, deferred_failures=deferred
            )
        except (OSError, RuntimeError, ValueError, KeyError, AssertionError) as exc:
            session.fail(f"Finalization failed: {exc}")
        else:
            finalized.append(session)

    unresolved = resolve_annotation_failures(deferred)
    for session in sessions:
        if session.game_dir.name in unresolved:
            session.fail(unresolved[session.game_dir.name])

    # An annotation failure can leave a published replay when the user chooses emit.
    if any(not s.config.skip_post_game_prompts for s in finalized):
        generate_all_website_data()
    if len(finalized) != len(sessions):
        logger.warning("Costs unavailable for %d unfinalized game(s)", len(sessions) - len(finalized))
    if finalized:
        print_run_cost_summary(finalized, result.game_costs, result.blunder_costs)
    failed = len(result.failures)
    logger.info(
        "Games requested: %d, launched: %d, completed: %d, failed: %d",
        result.requested,
        result.launched,
        result.completed,
        failed,
    )
    if failed:
        result.exit_code = 1 if pending else 2
    return result


def main() -> int:
    """Main orchestrator for game lifecycle management."""
    config = parse_args()
    setup_logging(debug=config.debug)
    if config.debug:
        os.environ["PUPPETEER_LOG_LEVEL"] = "DEBUG"
    return run_orchestrator(config).exit_code
