"""Capture a trusted adapter's event stream without reading its workspace or terminal output."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from magebench.common.llm_cost import write_cost_file
from magebench.game.game_log import GAME_LOG_TZ, GameLogWriter

ACTIVITIES = frozenset({"shell", "tool", "subagent", "compaction", "restart"})
_USAGE_KEYS = frozenset({"prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens"})
_TEXT_FIELDS = {"assistant_text": "reasoning", "reasoning_text": "thinking", "reasoning_summary": "reasoning_summary"}


def _number(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"Expected a non-negative integer for {field}")
    return value


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a nonempty string for {field}")
    return value


def _project(event: dict) -> dict:
    """Only the explicitly publishable part of a native event crosses into the game log."""
    kind = event["type"]
    if kind != "llm_response" and kind not in ACTIVITIES:
        raise ValueError("Unknown native event type")
    if not isinstance(event["native"], dict):
        raise TypeError("Expected a native record")
    when = datetime.fromisoformat(event["ts"])
    if when.tzinfo is None:
        raise ValueError("Native timestamps require a time zone")
    fields: dict = {"ts": when.astimezone(GAME_LOG_TZ).isoformat()}
    public = event["public"]
    if not isinstance(public, dict):
        raise TypeError("Expected an explicit public object")
    allowed = {"latency_ms", "usage"}
    if kind in {"llm_response", "compaction"}:
        allowed.add("cost_usd")
        if "cost_usd" in public:
            cost = public["cost_usd"]
            if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                raise ValueError("Expected a finite non-negative cost")
            fields["cost_usd"] = cost
    if kind == "llm_response":
        allowed.update(_TEXT_FIELDS)
        for key, dest in _TEXT_FIELDS.items():
            if key in public:
                fields[dest] = _identifier(public[key], key)
    else:
        fields["activity"] = kind
    if kind == "llm_response" and "model_call_ids" in event:
        ids = event["model_call_ids"]
        if (
            not isinstance(ids, list)
            or any(not isinstance(i, str) or not i.strip() for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Expected unique model call IDs")
        fields["model_call_ids"] = ids
    if public.keys() - allowed:
        raise ValueError("Unexpected public trace field")
    if "latency_ms" in public:
        fields["latency_ms"] = _number(public["latency_ms"], "latency_ms")
    if "usage" in public:
        usage = public["usage"]
        if not isinstance(usage, dict) or not usage or usage.keys() - _USAGE_KEYS:
            raise ValueError("Unexpected native usage fields")
        fields["usage"] = {k: _number(v, k) for k, v in usage.items()}
    return fields


@contextmanager
def external_trace(game_dir: Path, player: str, secrets: tuple[str, ...]) -> Iterator[Callable[[str], int]]:
    """Consume only this seat's trace frames, in the order supplied by the adapter."""
    sessions: dict[str, int] = {}
    turns: dict[int | None, dict[str, int]] = {}
    line_number = 0
    with (
        GameLogWriter(game_dir, player, suffix="llm_trace", secrets=secrets) as trace,
        GameLogWriter(game_dir, player, secrets=secrets) as log,
    ):

        def capture(line: str) -> int:
            nonlocal line_number
            line_number += 1
            try:
                record = json.loads(line)
                fields = _project(record)
                if "session_id" in record:
                    session = _identifier(record["session_id"], "session_id")
                    fields["agent_session"] = sessions.setdefault(session, log.session + len(sessions))
                if "turn_id" in record:
                    turn = _identifier(record["turn_id"], "turn_id")
                    session_turns = turns.setdefault(fields.get("agent_session"), {})
                    fields["agent_turn"] = session_turns.setdefault(turn, len(session_turns) + 1)
                if "cost_usd" in fields:
                    total = log.last_cumulative_cost_usd() + fields["cost_usd"]
                    if not math.isfinite(total):
                        raise ValueError("Invalid cumulative cost")
                    fields["cumulative_cost_usd"] = total
                    write_cost_file(game_dir, player, total)
                trace.emit("native_event", record=record)
                return log.emit("agent_activity" if "activity" in fields else "llm_response", **fields)
            except (KeyError, TypeError, ValueError, OverflowError):
                raise ValueError(f"Invalid native trace for {player} at line {line_number}") from None

        yield capture
