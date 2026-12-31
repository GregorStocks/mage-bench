"""Supporting stats generators for leaderboard data."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from magebench.game.game_export_types import (
    GameExport,
    LlmErrorEvent,
    LlmResponseEvent,
    is_pilot_player,
)
from magebench.leaderboard.common import collect_games, write_if_changed
from magebench.leaderboard.elo import player_key, split_key
from magebench.leaderboard.formats import derive_format
from magebench.leaderboard.registry import (
    capitalize_provider,
    derive_display_name,
    load_model_registry,
)

_GAME_TIMESTAMP_TZ = ZoneInfo("America/Los_Angeles")


def _build_model_metadata(key: str, model_registry: dict[str, str]) -> dict[str, str]:
    model_id, effort = split_key(key)
    display_name = model_registry.get(model_id) or derive_display_name(model_id)
    if effort:
        display_name = f"{display_name} ({effort})"
    provider_slug = model_id.split("/", 1)[0]
    metadata: dict[str, str] = {
        "modelId": model_id,
        "modelName": display_name,
        "provider": capitalize_provider(provider_slug),
    }
    if effort:
        metadata["reasoningEffort"] = effort
    return metadata


def _parse_game_timestamp(raw_ts: str | None) -> str:
    if not raw_ts:
        return ""
    try:
        dt = datetime.strptime(raw_ts, "%Y%m%d_%H%M%S").replace(tzinfo=_GAME_TIMESTAMP_TZ)
    except ValueError:
        return raw_ts
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


class ModelStats:
    """Accumulate per-model and epoch totals and latency samples across games."""

    def __init__(self, model_registry: dict[str, str]) -> None:
        self.model_registry = model_registry
        self.buckets: dict[tuple[str, int], dict[str, Any]] = {}
        self.latencies: dict[tuple[str, int], list[float]] = {}

    def add_game(self, game: GameExport) -> None:
        epoch = game.harness_epoch
        winner = game.winner

        name_to_key: dict[str, str] = {}
        for player in game.players:
            if not is_pilot_player(player):
                continue
            key = player_key(player.model, player.reasoning_effort)
            name_to_key[player.name] = key

            bucket_key = (key, epoch)
            if bucket_key not in self.buckets:
                self.buckets[bucket_key] = {
                    "gamesPlayed": 0,
                    "wins": 0,
                    "timerTimeoutLosses": 0,
                    "totalCostUsd": 0.0,
                    "totalToolCallsOk": 0,
                    "totalToolCallsFailed": 0,
                    "totalThinkingTimeSecs": 0.0,
                    "totalPromptTokens": 0,
                    "totalCompletionTokens": 0,
                    "totalCachedTokens": 0,
                    "totalReasoningTokens": 0,
                    "successfulResponses": 0,
                    "errors": {},
                    "contextResets": 0,
                }

            bucket = self.buckets[bucket_key]
            bucket["gamesPlayed"] += 1
            if winner == player.name:
                bucket["wins"] += 1
            if player.timed_out:
                bucket["timerTimeoutLosses"] += 1
            bucket["totalCostUsd"] += player.total_cost_usd or 0.0
            bucket["totalToolCallsOk"] += player.tool_calls_ok
            bucket["totalToolCallsFailed"] += player.tool_calls_failed
            bucket["totalThinkingTimeSecs"] += player.thinking_time_secs

        for event in game.llm_events:
            player_name = event.player
            if player_name not in name_to_key:
                continue
            key = name_to_key[player_name]
            bucket_key = (key, epoch)
            if bucket_key not in self.buckets:
                continue
            bucket = self.buckets[bucket_key]

            if isinstance(event, LlmResponseEvent):
                bucket["successfulResponses"] += 1
                usage = event.usage
                if usage is not None:
                    bucket["totalPromptTokens"] += usage.prompt_tokens or 0
                    bucket["totalCompletionTokens"] += usage.completion_tokens or 0
                    bucket["totalCachedTokens"] += usage.cached_tokens or 0
                    bucket["totalReasoningTokens"] += usage.reasoning_tokens or 0
            elif isinstance(event, LlmErrorEvent):
                error_type = event.error_type or "unknown"
                bucket["errors"][error_type] = bucket["errors"].get(error_type, 0) + 1
            elif event.type == "context_reset":
                bucket["contextResets"] += 1

        for index in range(len(game.llm_events) - 1):
            player_name = game.llm_events[index].player
            if player_name not in name_to_key:
                continue
            ts_a = game.llm_events[index].ts
            ts_b = game.llm_events[index + 1].ts
            if not ts_a or not ts_b:
                continue
            try:
                dt_a = datetime.fromisoformat(ts_a)
                dt_b = datetime.fromisoformat(ts_b)
            except ValueError:
                continue
            gap = (dt_b - dt_a).total_seconds()
            if gap > 0:
                key = name_to_key[player_name]
                self.latencies.setdefault((key, epoch), []).append(gap)

    def write(self, data_dir: Path) -> Path:
        for bucket_key, durations in self.latencies.items():
            if bucket_key not in self.buckets:
                continue
            bucket = self.buckets[bucket_key]
            durations.sort()
            count = len(durations)
            bucket["latencyP50"] = round(durations[count // 2], 1) if count > 0 else 0.0
            p95_index = min(math.ceil(count * 0.95) - 1, count - 1)
            bucket["latencyP95"] = round(durations[p95_index], 1) if count > 0 else 0.0
            bucket["latencySamples"] = count

        for bucket in self.buckets.values():
            bucket.setdefault("latencyP50", 0.0)
            bucket.setdefault("latencyP95", 0.0)
            bucket.setdefault("latencySamples", 0)

        models_out: dict[str, Any] = {}
        for (key, epoch), bucket in self.buckets.items():
            if key not in models_out:
                models_out[key] = {**_build_model_metadata(key, self.model_registry), "epochs": {}}
            bucket["totalCostUsd"] = round(bucket["totalCostUsd"], 4)
            bucket["totalThinkingTimeSecs"] = round(bucket["totalThinkingTimeSecs"], 1)
            models_out[key]["epochs"][str(epoch)] = bucket

        output: dict[str, Any] = {
            "generatedAt": datetime.now(UTC).isoformat(),
            "models": dict(sorted(models_out.items())),
        }

        data_dir.mkdir(parents=True, exist_ok=True)
        output_path = data_dir / "model-stats.json"
        write_if_changed(output_path, json.dumps(output, indent=2) + "\n")
        return output_path


def generate_model_stats(games_dir: Path, data_dir: Path, models_json: Path) -> Path:
    """Generate just the per-model operational stats."""
    stats = ModelStats(load_model_registry(models_json))
    collect_games(games_dir, stats.add_game)
    return stats.write(data_dir)


class InternalsData:
    """Collect per-game per-player points for the internals trend charts."""

    def __init__(self, model_registry: dict[str, str]) -> None:
        self.model_registry = model_registry
        self.games: list[dict[str, Any]] = []

    def add_game(self, game: GameExport) -> None:
        winner = game.winner

        name_to_key: dict[str, str] = {}
        for player in game.players:
            if not is_pilot_player(player):
                continue
            name_to_key[player.name] = player_key(player.model, player.reasoning_effort)

        player_responses: dict[str, int] = {}
        player_timeouts: dict[str, int] = {}
        player_other_errors: dict[str, int] = {}
        player_context_resets: dict[str, int] = {}
        player_prompt_tokens: dict[str, int] = {}
        player_completion_tokens: dict[str, int] = {}
        player_cached_tokens: dict[str, int] = {}
        player_reasoning_tokens: dict[str, int] = {}
        player_latencies: dict[str, list[float]] = {}
        last_ts: dict[str, datetime] = {}

        for event in game.llm_events:
            player_name = event.player
            if player_name not in name_to_key:
                continue

            if isinstance(event, LlmResponseEvent):
                player_responses[player_name] = player_responses.get(player_name, 0) + 1
                usage = event.usage
                if usage is not None:
                    player_prompt_tokens[player_name] = player_prompt_tokens.get(player_name, 0) + (
                        usage.prompt_tokens or 0
                    )
                    player_completion_tokens[player_name] = player_completion_tokens.get(player_name, 0) + (
                        usage.completion_tokens or 0
                    )
                    player_cached_tokens[player_name] = player_cached_tokens.get(player_name, 0) + (
                        usage.cached_tokens or 0
                    )
                    player_reasoning_tokens[player_name] = player_reasoning_tokens.get(player_name, 0) + (
                        usage.reasoning_tokens or 0
                    )
            elif isinstance(event, LlmErrorEvent):
                error_type = event.error_type or "unknown"
                if error_type == "timeout":
                    player_timeouts[player_name] = player_timeouts.get(player_name, 0) + 1
                else:
                    player_other_errors[player_name] = player_other_errors.get(player_name, 0) + 1
            elif event.type == "context_reset":
                player_context_resets[player_name] = player_context_resets.get(player_name, 0) + 1

            event_ts = event.ts
            if event_ts:
                try:
                    ts = datetime.fromisoformat(event_ts)
                except ValueError:
                    continue
                if player_name in last_ts:
                    gap = (ts - last_ts[player_name]).total_seconds()
                    if gap > 0:
                        player_latencies.setdefault(player_name, []).append(gap)
                last_ts[player_name] = ts

        player_records: list[dict[str, Any]] = []
        for player in game.players:
            if not is_pilot_player(player):
                continue
            key = player_key(player.model, player.reasoning_effort)
            durations = player_latencies.get(player.name)
            if durations is not None:
                durations.sort()
                latency_p50 = round(durations[len(durations) // 2], 1)
            else:
                latency_p50 = None
            player_records.append(
                {
                    "key": key,
                    "modelName": _build_model_metadata(key, self.model_registry)["modelName"],
                    "won": winner == player.name,
                    "timedOut": bool(player.timed_out),
                    "costUsd": round(player.total_cost_usd or 0.0, 4),
                    "promptTokens": player_prompt_tokens.get(player.name, 0),
                    "completionTokens": player_completion_tokens.get(player.name, 0),
                    "cachedTokens": player_cached_tokens.get(player.name, 0),
                    "reasoningTokens": player_reasoning_tokens.get(player.name, 0),
                    "toolCallsOk": player.tool_calls_ok,
                    "toolCallsFailed": player.tool_calls_failed,
                    "thinkingTimeSecs": round(player.thinking_time_secs, 1),
                    "responses": player_responses.get(player.name, 0),
                    "timeouts": player_timeouts.get(player.name, 0),
                    "otherErrors": player_other_errors.get(player.name, 0),
                    "contextResets": player_context_resets.get(player.name, 0),
                    "latencyP50": latency_p50,
                }
            )

        self.games.append(
            {
                "id": game.id,
                "ts": _parse_game_timestamp(game.timestamp),
                "epoch": game.harness_epoch,
                "format": derive_format(game),
                "players": player_records,
            }
        )

    def write(self, data_dir: Path) -> Path:
        self.games.sort(key=lambda game: game["ts"])

        output: dict[str, Any] = {
            "generatedAt": datetime.now(UTC).isoformat(),
            "games": self.games,
        }

        data_dir.mkdir(parents=True, exist_ok=True)
        output_path = data_dir / "internals-data.json"
        write_if_changed(output_path, json.dumps(output, indent=2) + "\n")
        return output_path


def generate_internals_data(games_dir: Path, data_dir: Path, models_json: Path) -> Path:
    """Generate just the internals trend charts."""
    stats = InternalsData(load_model_registry(models_json))
    collect_games(games_dir, stats.add_game)
    return stats.write(data_dir)


def generate_blunder_stats(data_dir: Path) -> Path:
    """Read blunder-stats.jsonl and write blunder-internals.json."""
    jsonl_path = data_dir / "blunder-stats.jsonl"
    records: list[dict[str, Any]] = []
    if jsonl_path.exists():
        for line in jsonl_path.read_text().splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))

    records.sort(key=lambda record: record["ts"] if "ts" in record else "")

    output: dict[str, Any] = {
        "generatedAt": datetime.now(UTC).isoformat(),
        "runs": records,
    }

    data_dir.mkdir(parents=True, exist_ok=True)
    output_path = data_dir / "blunder-internals.json"
    write_if_changed(output_path, json.dumps(output, indent=2) + "\n")
    return output_path
