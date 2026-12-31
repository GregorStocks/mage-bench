"""Elo and placement helpers for leaderboard generation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from magebench.game.game_export_types import Action, Player
from magebench.game.game_log import LOST_GAME_RE
from magebench.leaderboard.registry import rating_key

_ELO_START = 1600
_ELO_K = 32


def elimination_order(actions: list[Action]) -> list[str]:
    """Keep only the elimination order needed by Elo for older exports."""
    eliminations = []
    for action in actions:
        message = action.message
        match = LOST_GAME_RE.match(message) if message else None
        if match:
            eliminations.append(match.group(1))
    return eliminations


def extract_placements(game: Mapping[str, object]) -> dict[str, int]:
    """Extract player placements from game data."""
    players_obj = game["players"]
    assert isinstance(players_obj, list), f"game {game.get('id', '<unknown>')}: players must be a list"
    players: list[Player] = []
    for index, player in enumerate(players_obj):
        assert isinstance(player, Player), f"game {game.get('id', '<unknown>')}: players[{index}] must be a Player"
        players.append(player)

    placements = {player.name: player.placement for player in players if player.placement is not None}
    if placements:
        return placements

    winner = game.get("winner")
    assert winner is None or isinstance(winner, str), (
        f"game {game.get('id', '<unknown>')}: winner must be a string or null"
    )

    # A standalone game summary can supply just the winner. Archive entries also
    # include the order in which players lost, even when the list is empty.
    if "eliminations" not in game:
        if not winner:
            return {}
        return {player.name: 1 if player.name == winner else 2 for player in players}

    eliminations = game["eliminations"]
    assert isinstance(eliminations, list)
    player_names = [player.name for player in players]
    if winner:
        placements[winner] = 1
        for index, name in enumerate(reversed(eliminations)):
            placements[name] = index + 2
    elif eliminations:
        surviving = [name for name in player_names if name not in eliminations]
        for name in surviving:
            placements[name] = 1
        for index, name in enumerate(reversed(eliminations)):
            placements[name] = len(surviving) + index + 1

    return placements


def compute_elo_ratings(
    games_index: list[dict[str, Any]],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Compute Elo ratings from 1v1 game history."""
    ratings: dict[str, float] = {}
    per_game: list[dict[str, Any]] = []

    sorted_games = sorted(games_index, key=lambda game: game["timestamp"] if "timestamp" in game else "")

    for game in sorted_games:
        seats = [(player, key) for player in game["players"] if (key := rating_key(player)) is not None]
        if not seats:
            continue
        keys = [key for _, key in seats]
        for key in keys:
            ratings.setdefault(key, float(_ELO_START))

        before = {key: round(ratings[key]) for key in keys}
        if len(seats) == 2 and keys[0] != keys[1]:
            placements = extract_placements(game)
            a, b = (placements.get(player.name) for player, _ in seats)
            if a == 1 or b == 1:
                key_a, key_b = keys
                expected_a = 1.0 / (1.0 + 10.0 ** ((ratings[key_b] - ratings[key_a]) / 400.0))
                delta = _ELO_K * (float(a == 1) - expected_a)
                ratings[key_a] += delta
                ratings[key_b] -= delta

        per_game.append(
            {
                "id": game["id"],
                "players": [
                    {"key": key, "ratingBefore": before[key], "ratingAfter": round(ratings[key])} for key in keys
                ],
            }
        )

    final: dict[str, int] = {}
    for key, rating in ratings.items():
        final[key] = round(rating)
    return final, per_game
