"""LLM event parsing helpers for game export construction."""

import json
from collections import defaultdict
from datetime import datetime
from heapq import merge
from pathlib import Path

from magebench.game.game_log import GAME_LOG_TZ

_LLM_EVENT_TYPES = {
    "game_start",
    "llm_response",
    "stall",
    "context_reset",
    "llm_error",
    "auto_pilot_mode",
}


def compute_thinking_time(llm_events: list[dict]) -> dict[str, float]:
    """Compute per-player thinking time from sorted LLM events.

    For each consecutive pair of events, the time gap is attributed to the
    player of the earlier event. This approximates wall-clock time each player
    spent with priority (similar to a chess clock).

    Returns {player_name: total_seconds}.
    """
    thinking: dict[str, float] = {}
    for i in range(len(llm_events) - 1):
        player = llm_events[i].get("player")
        if not player:
            continue
        ts_a = llm_events[i].get("ts")
        ts_b = llm_events[i + 1].get("ts")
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


def compute_tool_call_counts(llm_events: list[dict]) -> dict[str, tuple[int, int]]:
    """Compute successful/failed tool call counts from exported llm_events."""
    player_tool_calls: dict[str, tuple[int, int]] = {}
    for event in llm_events:
        if event.get("type") != "tool_call":
            continue
        player = event["player"]
        ok, failed = player_tool_calls.get(player, (0, 0))
        result = json.loads(event["result"])
        if result.get("success") is False or "error" in result or "error_code" in result:
            player_tool_calls[player] = (ok, failed + 1)
        else:
            player_tool_calls[player] = (ok + 1, failed)

    return player_tool_calls


def _export_mcp_call(raw: dict, location: str) -> dict:
    """Project a local record into the public tool event without raw text or transport IDs."""
    if not isinstance(raw["arguments"], dict) or type(raw["game_seq"]) is not int:
        raise ValueError(f"{location}: invalid MCP arguments or game_seq")
    if "rpc_error" in raw:
        error = raw["rpc_error"]
        result = {"success": False, "error": error["message"], "error_code": error["code"]}
    else:
        result = raw["result"]
        if not isinstance(raw["text"], str) or not isinstance(result, dict):
            raise ValueError(f"{location}: invalid MCP result")
        if "game_seq" in result and result["game_seq"] != raw["game_seq"]:
            raise ValueError(f"{location}: inconsistent MCP game_seq")
    event = {
        "type": "tool_call",
        "player": raw["player"],
        # Error logs and runner timestamps use the game log time zone.
        "ts": datetime.fromisoformat(raw["ts"]).astimezone(GAME_LOG_TZ).isoformat(),
        "_started_at": raw["started_at"],
        "mcp_seq": raw["seq"],
        "tool": raw["tool"].strip(),
        "args": raw["arguments"],
        "result": json.dumps(result, separators=(",", ":"), ensure_ascii=False),
        "game_seq": raw["game_seq"],
        "latency_ms": raw["latency_ms"],
    }
    if "response_seq" in raw:
        if type(raw["response_seq"]) is not int or raw["response_seq"] < 1:
            raise ValueError(f"{location}: invalid native response id")
        event["response_seq"] = raw["response_seq"]
    return event


def _read_mcp_calls(game_dir: Path, seats: list[str]) -> list[dict]:
    """The bridge is authoritative for game tools, even when a runner produced no log."""
    calls: list[dict] = []
    game_ids: set[str] = set()
    manifest_path = game_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        game_ids.add(manifest["game_id"])
        if manifest["seats"] != seats:
            raise ValueError(f"{manifest_path}: inconsistent game seats")
    expected = [game_dir / f"seat-{seat}-mcp.jsonl" for seat in range(len(seats))]
    if set(expected) != set(game_dir.glob("seat-*-mcp.jsonl")):
        raise ValueError(f"{game_dir}: expected one MCP log per seat for {seats}")
    for seat, (player, path) in enumerate(zip(seats, expected, strict=True)):
        sequences: set[int] = set()
        with path.open() as entries:
            for line_no, line in enumerate(entries, 1):
                raw = json.loads(line)
                location = f"{path}:{line_no}"
                if raw["type"] != "tool_call" or raw["player"] != player or raw["seat"] != seat:
                    raise ValueError(f"{location}: expected MCP call for seat {seat} ({player})")
                game_ids.add(raw["game_id"])
                seq = raw["seq"]
                if (
                    type(seq) is not int
                    or seq < 1
                    or seq in sequences
                    or raw["call_id"] != f"{raw['game_id']}:{seat}:{seq}"
                ):
                    raise ValueError(f"{location}: invalid or duplicate MCP call identity")
                sequences.add(seq)
                calls.append(_export_mcp_call(raw, location))
        # Calls can finish out of request order, including a pass unblocked by a concession.
        if sequences and max(sequences) != len(sequences):
            raise ValueError(f"{path}: gap in MCP call sequence")
    if len(game_ids) > 1:
        raise ValueError(f"{game_dir}: MCP calls belong to different games")
    return calls


def _order_events(events: list[dict]) -> list[dict]:
    """Merge the two ordered streams per seat, then interleave seats by game position."""
    by_player: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        by_player[event["player"]].append(event)

    ordered: list[tuple[int, str, int, dict]] = []
    for player, timeline in by_player.items():
        # A blocked pass can finish later than a subsequent call. Preserve both
        # writers' counters and use the clock only to interleave the two sources.
        calls = sorted((e for e in timeline if e["type"] == "tool_call"), key=lambda e: e["mcp_seq"])
        native = sorted((e for e in timeline if e["type"] != "tool_call"), key=lambda e: e["seq"])
        stream = merge(native, calls, key=lambda e: datetime.fromisoformat(e.get("_started_at", e["ts"])))
        responses: dict[int, int] = {}
        position = 0
        for seq, event in enumerate(stream, 1):
            if event["type"] == "llm_response":
                if event["seq"] in responses:
                    raise ValueError(f"Duplicate native response for {player}: {event['seq']}")
                responses[event["seq"]] = seq
            event["seq"] = seq
            # Lifecycle events may have no game position of their own.
            if "game_seq" in event:
                position = max(position, event["game_seq"])
            ordered.append((position, player, seq, event))

        for call in calls:
            del call["_started_at"]
            if "response_seq" in call:
                ref = call.pop("response_seq")
                # A bridge log is also usable without any native trace.
                if native:
                    if ref not in responses:
                        raise ValueError(f"Missing native response for {player}: {ref}")
                    call["response_seq"] = responses[ref]
    return [event for _, _, _, event in sorted(ordered)]


def read_llm_events(
    game_dir: Path,
    *,
    seats: list[str],
) -> tuple[
    list[dict],
    dict[str, float],
    dict[str, list[str]],
    dict[str, tuple[int, int]],
    dict[str, float],
]:
    """Join native responses and lifecycle events with the bridge's tool calls.

    Returns (llm_events ordered by game position, {player_name: total_cost_usd},
    {player_name: available_tools}, {player_name: (ok_count, failed_count)},
    {player_name: thinking_time_secs}).
    """
    events = _read_mcp_calls(game_dir, seats)
    player_costs: dict[str, float] = {}
    player_tools: dict[str, list[str]] = {}

    for path in sorted(game_dir.glob("*_llm.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            raw = json.loads(line)

            event_type = raw["type"]
            player = raw["player"]
            if player not in seats:
                raise ValueError(f"{path}: unknown agent {player}")

            if event_type == "game_end" and "total_cost_usd" in raw:
                player_costs[player] = raw["total_cost_usd"]
            elif "cumulative_cost_usd" in raw:
                player_costs[player] = raw["cumulative_cost_usd"]

            if event_type == "game_start" and "available_tools" in raw:
                player_tools[player] = raw["available_tools"]

            if event_type not in _LLM_EVENT_TYPES:
                continue

            exported: dict = {
                "ts": raw["ts"],
                "seq": raw["seq"],
                "player": player,
                "type": event_type,
            }

            game_seq = raw.get("game_seq")

            if event_type == "game_start":
                model = raw.get("model")
                if model is not None:
                    exported["model"] = model
                available_tools = raw.get("available_tools")
                if available_tools is not None:
                    exported["available_tools"] = available_tools
            elif event_type == "llm_response":
                exported["reasoning"] = raw.get("reasoning")
                if raw.get("thinking"):
                    exported["thinking"] = raw["thinking"]
                if raw.get("tool_calls"):
                    exported["tool_calls"] = raw["tool_calls"]
                usage = raw.get("usage")
                if usage:
                    exported["usage"] = {
                        "prompt_tokens": usage.get("prompt_tokens", 0),
                        "completion_tokens": usage.get("completion_tokens", 0),
                    }
                    if usage.get("cached_tokens"):
                        exported["usage"]["cached_tokens"] = usage["cached_tokens"]
                    if usage.get("reasoning_tokens"):
                        exported["usage"]["reasoning_tokens"] = usage["reasoning_tokens"]
                if "cost_usd" in raw:
                    exported["cost_usd"] = raw["cost_usd"]
            elif event_type == "stall":
                exported["turns_without_progress"] = raw.get("turns_without_progress", 0)
                last_tools = raw.get("last_tools")
                if last_tools is not None:
                    exported["last_tools"] = last_tools
            elif event_type == "context_reset":
                exported["reason"] = raw["reason"]
            elif event_type == "llm_error":
                exported["error_type"] = raw["error_type"]
                exported["error_message"] = raw["error_message"]
            elif event_type == "auto_pilot_mode":
                exported["reason"] = raw["reason"]

            if game_seq is not None:
                exported["game_seq"] = game_seq

            events.append(exported)

    # Thinking time uses completion timestamps, independently of replay order.
    events.sort(key=lambda e: datetime.fromisoformat(e["ts"]))

    player_tool_calls = compute_tool_call_counts(events)
    player_thinking = compute_thinking_time(events)

    return _order_events(events), player_costs, player_tools, player_tool_calls, player_thinking
