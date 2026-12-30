"""Post-game export and annotation helpers for orchestrator runs."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from openai import OpenAIError

from magebench.analysis.blunder.blunder_analysis import BlunderAnalysisError
from magebench.analysis.blunder.blunder_analysis import main as _analyze_blunders
from magebench.common.log import get_logger
from magebench.game.export_game import GameExportError
from magebench.game.export_game import export_game as _export_game

logger = get_logger(__name__)


@dataclass
class AnnotationFailure:
    """A game that was exported but failed annotation, pending user decision."""

    final_path: Path
    error: str
    game_id: str
    tournament_id: str | None


def _attempt_annotation(gz_path: Path, max_retries: int = 2) -> tuple[str | None, float]:
    """Try to annotate a game file, with automatic retries."""
    last_error = ""
    for attempt in range(1 + max_retries):
        try:
            cost = _analyze_blunders(str(gz_path))
            return None, cost
        except (BlunderAnalysisError, OpenAIError) as exc:
            last_error = str(exc)
            logger.warning("  Annotation attempt %d failed: %s", attempt + 1, exc)
            if attempt < max_retries:
                logger.warning("  Retrying (%d/%d)...", attempt + 2, 1 + max_retries)
    return last_error, 0.0


def _prompt_annotation_failure(failure: AnnotationFailure) -> str:
    """Ask the user what to do about a failed annotation."""
    logger.warning("  Annotation failed for %s: %s", failure.game_id, failure.error)
    prompt = "  [r]etry / [e]mit without annotation"
    if failure.tournament_id is None:
        prompt += " / [s]kip"
    while True:
        try:
            answer = input(prompt + "? ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            logger.info("")
            return "skip"
        if answer in ("r", "retry"):
            return "retry"
        if answer in ("e", "emit"):
            return "emit"
        if failure.tournament_id is None and answer in ("s", "skip"):
            return "skip"
        logger.info("  Unrecognized answer: %r", answer)


def _finalize_export(tmp_path: Path, final_path: Path) -> None:
    """Move an exported game from its temp location to the final website path."""
    tmp_path.replace(final_path)
    size_kb = final_path.stat().st_size // 1024
    logger.info("  Exported for website: %s (%d KB)", final_path, size_kb)


def resolve_annotation_failures(failures: list[AnnotationFailure]) -> dict[str, str]:
    """Prompt the user about each deferred annotation failure."""
    unresolved: dict[str, str] = {}
    if not failures:
        return unresolved
    logger.info("  %d game(s) failed annotation:", len(failures))
    for failure in failures:
        while True:
            action = _prompt_annotation_failure(failure)
            if action == "retry":
                err, _cost = _attempt_annotation(failure.final_path, max_retries=0)
                if err is None:
                    break
                failure.error = err
                continue
            unresolved[failure.game_id] = f"Blunder analysis failed: {failure.error}"
            # A tournament bracket already refers to the published replay.
            if action == "emit" or failure.tournament_id is not None:
                break
            failure.final_path.unlink(missing_ok=True)
            logger.info("  Skipped %s", failure.game_id)
            break
    return unresolved


def export_and_analyze(
    game_dir: Path,
    project_root: Path,
    *,
    deferred_failures: list[AnnotationFailure] | None = None,
    tournament_id: str | None = None,
) -> float:
    """Publish a completed game atomically and optionally run blunder analysis."""
    website_games_dir = project_root / "website" / "public" / "games"
    website_games_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=website_games_dir) as tmp_dir:
        tmp_path = _export_game(game_dir, Path(tmp_dir), tournament_id=tournament_id)
        final_path = website_games_dir / tmp_path.name
        _finalize_export(tmp_path, final_path)

    if not os.environ.get("OPENROUTER_API_KEY"):
        return 0.0

    err, cost = _attempt_annotation(final_path)
    if err is None:
        return cost

    failure = AnnotationFailure(final_path, err, game_dir.name, tournament_id)
    if deferred_failures is not None:
        deferred_failures.append(failure)
        logger.info("  Deferred annotation failure for %s (will ask at end)", game_dir.name)
    elif unresolved := resolve_annotation_failures([failure]):
        raise GameExportError(unresolved[game_dir.name])
    return 0.0
