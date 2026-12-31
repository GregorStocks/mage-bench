"""Generate leaderboard data from game results using Elo ratings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import magebench.leaderboard.common as _common
import magebench.leaderboard.elo as _elo
import magebench.leaderboard.formats as _formats
import magebench.leaderboard.registry as _registry
from magebench.game.game_export_types import GameExport, Player

# Severity weights for blunder index. Higher weight = worse blunder.
# Questionable moves are excluded; they're tracked but do not count.
BLUNDER_WEIGHTS: dict[str, int] = {
    "minor": 1,
    "moderate": 2,
    "major": 4,
}

# Minimum blunder analysis version for "acceptable" annotations. Games
# analyzed below this show an "(older analysis)" tag on the website.
# (See BLUNDER_SCRIPT_VERSION in magebench.analysis.blunder.blunder_analysis.)
MIN_BLUNDER_VERSION = 11


@dataclass(slots=True)
class _Results:
    """Totals for one competitor, shared by the rated and exhibition tables."""

    player: Player
    games: int = 0
    wins: int = 0
    timeouts: int = 0
    cost: float = 0.0
    cost_samples: int = 0
    subscriptions: int = 0
    tools_ok: int = 0
    tools_failed: int = 0
    thinking: float = 0.0
    blunders: float = 0.0
    turns: int = 0

    def add(self, player: Player, turns: int, blunders: float, *, won: bool) -> None:
        self.games += 1
        self.wins += won
        self.timeouts += bool(player.timed_out)
        cost = _registry.api_cost(player)
        if cost is not None:
            self.cost += cost
            self.cost_samples += 1
        if player.inference is not None and player.inference.billing == "subscription":
            self.subscriptions += 1
        self.tools_ok += player.tool_calls_ok
        self.tools_failed += player.tool_calls_failed
        self.thinking += player.thinking_time_secs
        self.blunders += blunders
        self.turns += turns

    def row(self, model_registry: dict[str, str], rating: int | None) -> dict[str, Any]:
        identity = _registry.competitor_metadata(self.player, model_registry)
        effort = identity.pop("reasoningEffort", None)
        row = {
            **identity,
            "rating": rating,
            "gamesPlayed": self.games,
            "winRate": round(self.wins / self.games, 4),
            "timeoutLosses": self.timeouts,
            "timeoutLossRate": round(self.timeouts / self.games, 4),
            "avgApiCost": round(self.cost / self.cost_samples, 2) if self.cost_samples else None,
            "avgToolCallsOk": round(self.tools_ok / self.games, 1),
            "avgToolCallsFailed": round(self.tools_failed / self.games, 1),
            "avgThinkingTimeSecs": round(self.thinking / self.games, 1),
            "blunderScore": round(self.blunders / self.turns, 2),
        }
        if effort is not None:
            row["reasoningEffort"] = effort
        if self.player.competitor_key is not None:
            row.update(apiCostSamples=self.cost_samples, subscriptionGames=self.subscriptions)
        return row


def _standings(
    games: list[dict[str, Any]], model_registry: dict[str, str], ratings: dict[str, int] | None
) -> list[dict[str, Any]]:
    stats: dict[str, _Results] = {}
    for game in games:
        annotations = game.get("annotations")
        assert annotations is not None, f"Game {game.get('id')} has no annotations"
        turns = game["total_turns"]
        assert turns > 0, f"Game {game.get('id')} has no turns"
        blunders: dict[str, float] = {}
        for annotation in annotations:
            if annotation.type == "blunder" and annotation.player:
                blunders[annotation.player] = blunders.get(annotation.player, 0) + BLUNDER_WEIGHTS.get(
                    annotation.severity, 0
                )

        for player in game["players"]:
            key = _registry.rating_key(player)
            if key is None:
                continue
            if key not in stats:
                stats[key] = _Results(player)
            stats[key].add(player, turns, blunders.get(player.name, 0), won=game["winner"] == player.name)

    rows = [s.row(model_registry, ratings[key] if ratings is not None else None) for key, s in stats.items()]
    metric = "rating" if ratings is not None else "winRate"
    rows.sort(
        key=lambda r: (
            -r[metric],
            -r["gamesPlayed"],
            r["modelId"] is None,
            r["modelId"],
            "reasoningEffort" in r,
            r.get("reasoningEffort"),
            _registry.standings_key(r),
        )
    )
    return rows


def compute_thinking_time(llm_events: list[dict]) -> dict[str, float]:
    """Compute per-player thinking time from sorted LLM events."""
    thinking: dict[str, float] = {}
    for index in range(len(llm_events) - 1):
        player = llm_events[index].get("player")
        if not player:
            continue
        ts_a = llm_events[index].get("ts")
        ts_b = llm_events[index + 1].get("ts")
        if not ts_a or not ts_b:
            continue
        try:
            dt_a = datetime.fromisoformat(ts_a)
            dt_b = datetime.fromisoformat(ts_b)
        except ValueError:
            continue
        gap = (dt_b - dt_a).total_seconds()
        if gap > 0:
            thinking[player] = thinking.get(player, 0.0) + gap
    return thinking


def generate_leaderboard(
    games_index: list[dict[str, Any]],
    model_registry: dict[str, str],
) -> tuple[dict[str, Any], dict[str, dict[str, dict[str, int]]]]:
    """Aggregate game results into leaderboard data."""
    scored_games = [game for game in games_index if game.get("winner") and not game.get("tournament")]
    final_ratings, per_game = _elo.compute_elo_ratings(scored_games)

    ratings_by_game: dict[str, dict[str, dict[str, int]]] = {}
    for game_entry in per_game:
        game_id = game_entry["id"]
        ratings_by_game[game_id] = {
            player["key"]: {
                "before": player["ratingBefore"],
                "after": player["ratingAfter"],
            }
            for player in game_entry["players"]
        }

    return {
        "generatedAt": datetime.now(UTC).isoformat(),
        "totalGames": len(scored_games),
        "models": _standings(scored_games, model_registry, final_ratings),
    }, ratings_by_game


def generate_exhibition_leaderboard(
    games_index: list[dict[str, Any]],
    model_registry: dict[str, str],
) -> dict[str, Any]:
    """Aggregate exhibition game results into stats-only leaderboard."""
    scored_games = [game for game in games_index if game.get("winner")]
    return {
        "generatedAt": datetime.now(UTC).isoformat(),
        "totalGames": len(scored_games),
        "exhibition": True,
        "models": _standings(scored_games, model_registry, None),
    }


def generate_all_leaderboards(
    games_index: list[dict[str, Any]],
    model_registry: dict[str, str],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, dict[str, int]]]]:
    """Generate per-format leaderboards plus a combined view."""
    games_by_format: dict[str, list[dict[str, Any]]] = {fmt: [] for fmt in _formats.FORMAT_POOLS}
    for game in games_index:
        game_format = _formats.derive_format(game)
        if game_format in games_by_format:
            games_by_format[game_format].append(game)

    format_results: dict[str, dict[str, Any]] = {}
    ratings_by_game: dict[str, dict[str, dict[str, int]]] = {}

    for game_format in _formats.RATED_POOLS:
        results, ratings = generate_leaderboard(games_by_format[game_format], model_registry)
        format_results[game_format] = results
        ratings_by_game.update(ratings)

    for game_format in _formats.EXHIBITION_POOLS:
        format_results[game_format] = generate_exhibition_leaderboard(games_by_format[game_format], model_registry)

    rated_games = [game for game_format in _formats.RATED_POOLS for game in games_by_format[game_format]]
    combined_results, _ = generate_leaderboard(rated_games, model_registry)
    format_results["combined"] = combined_results

    return format_results, ratings_by_game


@dataclass(frozen=True, slots=True)
class _AnnotationScore:
    """Only the fields used in scoring. Discard prose and model reasoning."""

    type: str
    player: str
    severity: str


class Leaderboard:
    """Keep compact game records for the chronological and per-season rating passes."""

    def __init__(self, model_registry: dict[str, str], inactive_statuses: dict[str, str] | None) -> None:
        self.model_registry = model_registry
        self.inactive_statuses = inactive_statuses
        self.games_index: list[dict[str, Any]] = []

    def add_game(self, game: GameExport) -> None:
        entry: dict[str, Any] = {
            "id": game.id,
            "timestamp": game.timestamp,
            "deck_type": game.deck_type,
            "total_turns": game.total_turns,
            "winner": game.winner,
            "players": game.players,
            "season": game.season,
            "tournament": game.tournament,
            "annotations": [_AnnotationScore(a.type, a.player, a.severity) for a in game.annotations],
        }
        if not any(player.placement is not None for player in game.players):
            entry["eliminations"] = _elo.elimination_order(game.actions)
        self.games_index.append(entry)

    def _mark_inactive(self, format_results: dict[str, Any]) -> None:
        if self.inactive_statuses is None:
            return
        for format_data in format_results.values():
            for model in format_data["models"]:
                key = _registry.standings_key(model)
                if key in self.inactive_statuses:
                    model["inactive"] = self.inactive_statuses[key]

    def _build_output(
        self,
        season_games: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        format_results, ratings = generate_all_leaderboards(season_games, self.model_registry)
        self._mark_inactive(format_results)
        combined_pool = format_results["combined"]
        total_games = sum(
            format_results[game_format]["totalGames"]
            for game_format in _formats.FORMAT_POOLS
            if game_format in format_results
        )
        return {
            "generatedAt": combined_pool["generatedAt"],
            "totalGames": total_games,
            "models": combined_pool["models"],
            "formats": format_results,
            "minBlunderVersion": MIN_BLUNDER_VERSION,
        }, ratings

    def write(self, data_dir: Path, public_data_dir: Path, current_season: int | None) -> Path:
        games_by_season: dict[int, list[dict[str, Any]]] = {}
        for game_entry in self.games_index:
            games_by_season.setdefault(game_entry["season"], []).append(game_entry)

        data_dir.mkdir(parents=True, exist_ok=True)
        all_ratings: dict[str, Any] = {}
        available_seasons: list[int] = sorted(games_by_season.keys())
        if current_season is not None and current_season not in available_seasons:
            available_seasons.append(current_season)
            available_seasons.sort()

        public_data_dir.mkdir(parents=True, exist_ok=True)

        for season_num in available_seasons:
            season_games = games_by_season.get(season_num)
            season_output, season_ratings = self._build_output(season_games if season_games is not None else [])
            season_output["availableSeasons"] = available_seasons
            season_path = public_data_dir / f"benchmark-results-season-{season_num}.json"
            _common.write_if_changed(season_path, json.dumps(season_output, indent=2) + "\n")
            all_ratings.update(season_ratings)

        rated_seasons = [season for season in available_seasons if season >= 1]
        if len(rated_seasons) == 1 and rated_seasons[0] in games_by_season:
            output, ratings_by_game = self._build_output(games_by_season[rated_seasons[0]])
        else:
            output, ratings_by_game = self._build_output([game for game in self.games_index if game["season"] >= 1])
        all_ratings.update(ratings_by_game)
        output["availableSeasons"] = available_seasons
        output_path = data_dir / "benchmark-results.json"
        _common.write_if_changed(output_path, json.dumps(output, indent=2) + "\n")

        ratings_path = public_data_dir / "ratings.json"
        # One game per line keeps the published history easy to review as new games land.
        lines = [f"  {json.dumps(game_id)}: {json.dumps(rows)}" for game_id, rows in all_ratings.items()]
        _common.write_if_changed(ratings_path, "{\n" + ",\n".join(lines) + "\n}\n")

        return output_path


def generate_leaderboard_file(
    games_dir: Path,
    data_dir: Path,
    models_json: Path,
    current_season: int | None = None,
) -> Path:
    """Generate just the leaderboards and ratings."""
    leaderboard = Leaderboard(
        _registry.load_model_registry(models_json),
        _registry.load_inactive_statuses(models_json.parent / "presets.json"),
    )
    _common.collect_games(games_dir, leaderboard.add_game)
    return leaderboard.write(data_dir, games_dir.parent / "data", current_season)
