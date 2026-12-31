"""Website-data orchestration for leaderboard-related outputs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from magebench.leaderboard.common import collect_games
from magebench.leaderboard.leaderboard import Leaderboard
from magebench.leaderboard.registry import load_inactive_statuses, load_model_registry
from magebench.leaderboard.stats import InternalsData, ModelStats, generate_blunder_stats

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
WEBSITE_GAMES_DIR = _ROOT / "website" / "public" / "games"
WEBSITE_DATA_DIR = _ROOT / "website" / "src" / "data"
MODELS_JSON = _ROOT / "puppeteer" / "models.json"
SEASON_JSON = _ROOT / "data" / "season.json"


def copy_season_data(
    data_dir: Path = WEBSITE_DATA_DIR,
    season_json: Path = SEASON_JSON,
) -> Path:
    """Copy the authoritative season state into the website data directory."""
    data_dir.mkdir(parents=True, exist_ok=True)
    dst = data_dir / "season.json"
    shutil.copy2(season_json, dst)
    return dst


def generate_all_website_data(
    games_dir: Path = WEBSITE_GAMES_DIR,
    data_dir: Path = WEBSITE_DATA_DIR,
    models_json: Path = MODELS_JSON,
    season_json: Path = SEASON_JSON,
) -> None:
    """Regenerate all website data: leaderboard, model stats, internals, blunder stats."""
    copy_season_data(data_dir=data_dir, season_json=season_json)
    season_data = json.loads(season_json.read_text())
    registry = load_model_registry(models_json)
    leaderboard = Leaderboard(registry, load_inactive_statuses(models_json.parent / "presets.json"))
    models = ModelStats(registry)
    internals = InternalsData(registry)
    collect_games(games_dir, leaderboard.add_game, models.add_game, internals.add_game)

    leaderboard.write(data_dir, games_dir.parent / "data", season_data["current_season"])
    models.write(data_dir)
    internals.write(data_dir)
    generate_blunder_stats(data_dir)
