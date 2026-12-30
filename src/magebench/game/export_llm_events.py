"""LLM event parsing helpers for game export construction."""

import json
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from magebench.game.game_log import GAME_LOG_TZ

_LLM_EVENT_TYPES = {
    "game_start",
    "llm_response",
    "agent_activity",
    "stall",
    "context_reset",
    "context_trim",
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
        event["_model_call_id"] = raw.get("model_call_id")
    return event


def _read_mcp_calls(game_dir: Path, seats: list[str]) -> tuple[list[dict], str | None]:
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
    return calls, next(iter(game_ids), None)


def _seat_events(native: list[dict], calls: list[dict]) -> Iterator[dict]:
    """Release results in request order, but never before a blocking call has returned."""
    index = 0
    for event in native:
        when = datetime.fromisoformat(event["ts"])
        while index < len(calls) and datetime.fromisoformat(calls[index]["ts"]) <= when:
            yield calls[index]
            index += 1
        yield event
    yield from calls[index:]


def _order_events(events: list[dict]) -> list[dict]:
    """Interleave completion-time-sorted events by game position, keeping both writers' counters."""
    by_player: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        by_player[event["player"]].append(event)

    ordered: list[tuple[int, str, int, dict]] = []
    for player, timeline in by_player.items():
        # Infer what this seat has seen in completion order. A later request
        # can return a board while an earlier pass is still blocked.
        observed = 0
        calls = []
        native = []
        for event in timeline:
            if event["type"] == "tool_call":
                observed = max(observed, event["game_seq"])
                calls.append(event)
            else:
                if event["type"] in ("llm_response", "agent_activity", "context_reset", "context_trim"):
                    event.setdefault("game_seq", observed)
                native.append(event)
        calls.sort(key=lambda e: e["mcp_seq"])
        native.sort(key=lambda e: e["seq"])
        responses: dict[int, int] = {}
        model_calls: dict[int, list[str]] = {}
        position = 0
        for seq, event in enumerate(_seat_events(native, calls), 1):
            if event["type"] == "llm_response":
                if event["seq"] in responses:
                    raise ValueError(f"Duplicate native response for {player}: {event['seq']}")
                if "_model_call_ids" in event:
                    model_calls[event["seq"]] = event.pop("_model_call_ids")
                responses[event["seq"]] = seq
            event["seq"] = seq
            # Lifecycle events may have no game position of their own.
            if "game_seq" in event:
                position = max(position, event["game_seq"])
            ordered.append((position, player, seq, event))

        for call in calls:
            if "response_seq" in call:
                ref = call.pop("response_seq")
                call_id = call.pop("_model_call_id")
                # A bridge log is also usable without any native trace.
                if native:
                    if ref not in responses:
                        raise ValueError(f"Missing native response for {player}: {ref}")
                    if ref in model_calls:
                        ids = model_calls[ref]
                        if call_id not in ids:
                            raise ValueError(f"Unknown model call for {player} response {ref}")
                        if len(ids) > 1:
                            call["model_call_index"] = ids.index(call_id)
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
    events, game_id = _read_mcp_calls(game_dir, seats)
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
            if player not in seats or path.name != f"{player}_llm.jsonl":
                raise ValueError(f"{path}: unexpected agent {player}")
            if ("game_id" in raw or "seat" in raw) and (
                raw["game_id"] != game_id or raw["seat"] != seats.index(player)
            ):
                raise ValueError(f"{path}: native event belongs to another game or seat")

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

            if event_type in ("llm_response", "agent_activity"):
                for key in ("agent_session", "agent_turn", "latency_ms"):
                    if key in raw:
                        exported[key] = raw[key]
                if "usage" in raw:
                    exported["usage"] = {
                        key: raw["usage"][key]
                        for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens")
                        if key in raw["usage"]
                    }

            if event_type == "game_start":
                model = raw.get("model")
                if model is not None:
                    exported["model"] = model
                available_tools = raw.get("available_tools")
                if available_tools is not None:
                    exported["available_tools"] = available_tools
            elif event_type == "llm_response":
                exported["reasoning"] = raw.get("reasoning")
                if "model_call_ids" in raw:
                    exported["_model_call_ids"] = raw["model_call_ids"]
                exported["reasoning_status"] = "unavailable"
                if raw.get("reasoning_summary"):
                    exported["reasoning_summary"] = raw["reasoning_summary"]
                    exported["reasoning_status"] = "summary"
                if raw.get("thinking"):
                    exported["thinking"] = raw["thinking"]
                    exported["reasoning_status"] = "emitted"
                if raw.get("tool_calls"):
                    exported["tool_calls"] = raw["tool_calls"]
                if "cost_usd" in raw:
                    exported["cost_usd"] = raw["cost_usd"]
            elif event_type == "agent_activity":
                exported["activity"] = raw["activity"]
            elif event_type == "context_trim":
                exported["messages_before"] = raw["messages_before"]
                exported["messages_after"] = raw["messages_after"]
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
