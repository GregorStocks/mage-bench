"""Log writing and summary helpers for orchestrator runs."""

from __future__ import annotations

import json
import shlex
import subprocess
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from magebench.common.log import get_logger
from magebench.game.competitors import Harness, Inference
from magebench.game.game_export_types import json_default
from magebench.game.game_log import read_decklist
from magebench.game.harness_epoch import HARNESS_EPOCH
from magebench.game.presets import (
    BUILTIN_DECISION_SECONDS,
    configured_harness,
    cpu_harness,
    load_presets,
    resolve_harness,
)
from magebench.orchestration.config import (
    CliPlayer,
    Config,
    CpuPlayer,
    ExternalPlayer,
    PilotPlayer,
)

if TYPE_CHECKING:
    from magebench.orchestration.batch_coordination import GameSession

logger = get_logger(__name__)


def run_git(cmd: str, cwd: Path) -> str:
    """Run a git command and return stripped stdout."""
    argv = ["git", *shlex.split(cmd)]
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            detail = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        else:
            detail = str(exc)
        raise RuntimeError(f"git command failed in {cwd}: {' '.join(argv)}: {detail}") from exc


def write_error_log(game_dir: Path) -> None:
    """Combine per-player error logs into a unified errors.log."""
    error_lines: list[str] = []
    for log_file in sorted(game_dir.glob("*_errors.log")):
        error_lines.extend(f"[{log_file.stem}] {line}" for line in log_file.read_text().splitlines() if line.strip())

    error_log = game_dir / "errors.log"
    if error_lines:
        error_log.write_text("\n".join(error_lines) + "\n")
        logger.info("  Errors: %d (see %s)", len(error_lines), error_log)
    else:
        error_log.write_text("No errors detected.\n")


def _seat_harness(player: PilotPlayer | ExternalPlayer | CliPlayer | CpuPlayer, project_root: Path) -> Harness:
    if isinstance(player, CpuPlayer):
        return cpu_harness(player.ai, project_root)
    if isinstance(player, PilotPlayer):
        assert player.system_prompt, f"Pilot {player.name} has no system prompt"
        return configured_harness(
            resolve_harness("pilot", load_presets(project_root / "puppeteer/presets.json")),
            player.system_prompt,
            BUILTIN_DECISION_SECONDS,
            player.max_interactions_per_turn,
        )
    return configured_harness(player.harness, player.objective, player.decision_timeout_seconds)


def write_game_meta(game_dir: Path, config: Config, project_root: Path) -> None:
    """Write game metadata with player configs, decklists, and git info."""
    assert config.game_type, "game_meta requires non-empty config.game_type"
    assert config.deck_type, "game_meta requires non-empty config.deck_type"
    players = []
    for player, ptype in config.players:
        entry: dict[str, object] = {"name": player.name, "type": ptype}
        if player.deck:
            entry["deck_path"] = player.deck
            deck_file = project_root / player.deck
            entry["decklist"] = read_decklist(deck_file)
        if player.deck_name:
            entry["deck_name"] = player.deck_name
        if player.deck_strategy:
            entry["deck_strategy"] = player.deck_strategy
        if isinstance(player, (PilotPlayer, ExternalPlayer, CliPlayer, CpuPlayer)):
            entry["harness"] = _seat_harness(player, project_root)
        if isinstance(player, CpuPlayer):
            entry["ai"] = player.ai
        if isinstance(player, CliPlayer):
            entry["tools"] = player.tools
            entry["model"] = player.route.model
            entry["inference"] = player.route.inference
            entry["reasoning_effort"] = player.route.effort
        if isinstance(player, ExternalPlayer):
            entry["tools"] = player.tools
            if player.inference is not None:
                entry["model"] = player.inference.model
                entry["inference"] = Inference.api(player.inference.provider, player.inference.openrouter_provider)
                if player.inference.reasoning_effort is not None:
                    entry["reasoning_effort"] = player.inference.reasoning_effort
        if isinstance(player, PilotPlayer):
            assert player.model, f"Pilot player {player.name} has no model (check preset)"
            entry["model"] = player.model
            entry["inference"] = Inference.api(
                player.provider,
                player.openrouter_provider,
                provider_order=player.provider_order,
                ignore_providers=player.ignore_providers,
            )
            if player.personality:
                entry["personality"] = player.personality
            entry["system_prompt"] = player.system_prompt
            if player.reasoning_effort:
                entry["reasoning_effort"] = player.reasoning_effort
        players.append(entry)

    meta = {
        "timestamp": config.timestamp,
        "config": config.run_tag,
        "game_type": config.game_type,
        "deck_type": config.deck_type,
        "harness_epoch": HARNESS_EPOCH,
        "season": json.loads((project_root / "data" / "season.json").read_text())["current_season"],
        "players": players,
        "git_branch": run_git("rev-parse --abbrev-ref HEAD", project_root),
        "git_commit": run_git("rev-parse --short HEAD", project_root),
    }
    if config.tournament_game:
        meta["tournament_game"] = True
    (game_dir / "game_meta.json").write_text(json.dumps(meta, indent=2, default=json_default) + "\n")


def print_game_summary(game_dir: Path, winner: str | None) -> float:
    """Summarize the authoritative result and the closed server and agent logs."""
    logger.info("=" * 60)
    logger.info("GAME SUMMARY")
    logger.info("=" * 60)
    if winner is None:
        logger.info("  Draw")
    else:
        logger.info("  Winner: %s", winner)
    max_turn = 0
    # Observer snapshots count rounds. The server advances a turn per player.
    with (game_dir / "server_game_events.jsonl").open() as events:
        for line in events:
            event = json.loads(line)
            if event["type"] == "turn_change":
                max_turn = max(max_turn, event["turn"])
    if max_turn > 0:
        logger.info("  Turns: %d", max_turn)

    # A model can propose calls that never run. Scripts and prefetches
    # can reach the bridge without a model response at all.
    player_calls: Counter[str] = Counter()
    for path in sorted(game_dir.glob("seat-*-mcp.jsonl")):
        with path.open() as entries:
            player_calls.update(json.loads(line)["player"] for line in entries)

    cost_files = sorted(game_dir.glob("*_cost.json"))
    total_cost = 0.0
    if cost_files or player_calls:
        logger.info("")
        for cost_file in cost_files:
            cost = json.loads(cost_file.read_text())["cost_usd"]
            player = cost_file.stem.removesuffix("_cost")
            total_cost += cost
            calls_str = f" ({player_calls.pop(player)} calls)" if player in player_calls else ""
            logger.info("  %s: $%.4f%s", player, cost, calls_str)
        for player, calls in player_calls.items():
            logger.info("  %s: %d calls", player, calls)
        if cost_files:
            logger.info("  Total: $%.4f in reported charges", total_cost)
        else:
            logger.info("  No dollar costs reported")

    logger.info("=" * 60)
    return total_cost


def print_run_cost_summary(
    sessions: list[GameSession],
    pilot_costs: dict[int, float],
    blunder_costs: dict[int, float],
) -> None:
    """Print aggregate costs for finalized games."""
    logger.info("")
    logger.info("=" * 60)
    logger.info("COST SUMMARY")
    logger.info("=" * 60)
    unpriced = {
        p.harness.name.capitalize()
        for session in sessions
        for p in session.config.external_players
        if isinstance(p, CliPlayer)
    }
    if unpriced:
        logger.info("  Totals exclude %s (token usage without a dollar cost).", ", ".join(sorted(unpriced)))
        if not any(pilot_costs.values()) and not any(blunder_costs.values()):
            logger.info("  No other charges reported")
            logger.info("=" * 60)
            return

    grand_pilot = 0.0
    grand_blunder = 0.0
    for session in sessions:
        pilot = pilot_costs[session.index]
        blunder = blunder_costs[session.index]
        grand_pilot += pilot
        grand_blunder += blunder

        if len(sessions) > 1:
            logger.info("  %s:", session.game_dir.name)
            logger.info("    Game:     $%.4f", pilot)
            logger.info("    Blunders: $%.4f", blunder)
            logger.info("    Subtotal: $%.4f", pilot + blunder)

    if len(sessions) == 1:
        logger.info("  Game:     $%.4f", grand_pilot)
        logger.info("  Blunders: $%.4f", grand_blunder)
    else:
        logger.info("")
        logger.info("  All games:    $%.4f", grand_pilot)
        logger.info("  All blunders: $%.4f", grand_blunder)

    logger.info("  Total:        $%.4f", grand_pilot + grand_blunder)
    logger.info("=" * 60)
