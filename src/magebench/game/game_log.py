"""Structured game logging: JSONL writer, decklist parser, post-game merge."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from zoneinfo import ZoneInfo

GAME_LOG_TZ = ZoneInfo("America/Los_Angeles")
# XMage 1.4.64 dropped the final period. Archived actions can use either spelling.
LOST_GAME_RE = re.compile(r"^(.+?) has lost the game\.?$")

_PRIVATE_FIELDS = re.compile(
    r"(?i)(?:authorization|headers|cookie|credentials|api[_-]?key|password|secret|private[_-]?key|"
    r"^token|(?:auth|access|session|refresh|id)[_-]?token|^environment|^env)$"
)
# Short phrases like the card name "Bearer of Silence" are ordinary game text.
_TOKEN = re.compile(r"(?i)\b(?:bearer\s+[\w./+=-]{10,}|sk-[\w-]{12,})")


def _redact_record(value: object, secrets: tuple[str, ...]) -> object:
    """Scrub structured auth fields and credentials embedded in native event text."""
    if isinstance(value, dict):
        return {key: _redact_record(item, secrets) for key, item in value.items() if not _PRIVATE_FIELDS.search(key)}
    if isinstance(value, list):
        return [_redact_record(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return _TOKEN.sub("[redacted]", value)
    return value


class GameLogWriter:
    """Appends JSONL events to {player}_llm.jsonl."""

    def __init__(self, game_dir: Path, player_name: str, suffix: str = "llm", *, secrets: tuple[str, ...] = ()) -> None:
        self._path = game_dir / f"{player_name}_{suffix}.jsonl"
        self._player = player_name
        self._secrets = secrets
        if any(not secret for secret in secrets):
            raise ValueError("Empty log redaction secret")
        self._identity = {}
        manifest_path = game_dir / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text())
            self._identity = {"game_id": manifest["game_id"], "seat": manifest["seats"].index(player_name)}
        self._seq = 0
        self.session = 1
        self._last_cumulative_cost_usd = 0.0
        # A restarted pilot must not reuse response IDs or overwrite its trace.
        if self._path.exists():
            with self._path.open() as previous:
                for line in previous:
                    row = json.loads(line)
                    if (
                        row["player"] != player_name
                        or row["seq"] != self._seq + 1
                        or any(row[key] != value for key, value in self._identity.items())
                    ):
                        raise ValueError(f"{self._path}: invalid previous event")
                    self._seq = row["seq"]
                    if "agent_session" in row:
                        self.session = max(self.session, row["agent_session"] + 1)
                    if "cumulative_cost_usd" in row:
                        self._last_cumulative_cost_usd = row["cumulative_cost_usd"]
        self._file = open(self._path, "a", opener=lambda path, flags: os.open(path, flags, 0o600))

    def emit(self, event_type: str, **fields: object) -> int:
        """Write an event and return its seat-local sequence for correlating MCP calls."""
        self._seq += 1
        ts = datetime.now(GAME_LOG_TZ).isoformat(timespec="microseconds")
        if "cumulative_cost_usd" in fields:
            cost_value = fields["cumulative_cost_usd"]
            assert isinstance(cost_value, (str, int, float)) and not isinstance(cost_value, bool), (
                f"cumulative_cost_usd must be a string or number, got {cost_value!r}"
            )
            try:
                self._last_cumulative_cost_usd = float(cost_value)
            except ValueError as exc:
                raise AssertionError(f"cumulative_cost_usd must parse as a float, got {cost_value!r}") from exc
        event = {
            "ts": ts,
            "seq": self._seq,
            "type": event_type,
            "player": self._player,
            **self._identity,
            **fields,
        }
        record = _redact_record(event, self._secrets)
        self._file.write(json.dumps(record, separators=(",", ":")) + "\n")
        self._file.flush()
        return self._seq

    def last_cumulative_cost_usd(self) -> float:
        return self._last_cumulative_cost_usd

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> GameLogWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()


def read_decklist(deck_path: Path) -> list[str]:
    """Parse a .dck file into a list of card entries (e.g. '1 Sol Ring')."""
    entries = []
    for line in deck_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and not line.startswith("//"):
            # .dck format: "1 [SET:123] Card Name" or "SB: 1 [SET:123] Card Name"
            entries.append(line)
    return entries


def _parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def merge_game_log(game_dir: Path) -> None:
    """Merge game event files into game.jsonl, sorted by game_seq then timestamp.

    Merges: server_game_events.jsonl, game_events.jsonl, bridge calls and native player events.
    Events with game_seq sort before events without, ordered by game_seq ascending.
    Events without game_seq fall back to timestamp ordering.
    """
    all_events: list[tuple[int | None, float | None, int, str]] = []
    order = 0

    # Collect from all source files
    for pattern in ["server_game_events.jsonl", "game_events.jsonl", "seat-*-mcp.jsonl", "*_llm.jsonl"]:
        for path in game_dir.glob(pattern):
            for line_num, line in enumerate(path.read_text().splitlines(), 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    if pattern == "*_llm.jsonl" and event["type"] == "tool_call":
                        continue  # The bridge already recorded this call.
                    # game_seq from server log (uses "seq") or observer's game_seq field
                    if path.name == "server_game_events.jsonl":
                        game_seq: int | None = event.get("seq")
                    else:
                        game_seq = event.get("game_seq")
                    ts_value = _parse_ts(event.get("ts"))
                    all_events.append((game_seq, ts_value, order, line))
                    order += 1
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path}:{line_num}: invalid game log entry") from exc

    # Sort: events with game_seq first (ascending), then by timestamp, then by read order
    def sort_key(item: tuple[int | None, float | None, int, str]) -> tuple[bool, int, bool, float, int]:
        game_seq, ts_value, read_order, _ = item
        return (
            game_seq is None,  # game_seq events first
            game_seq or 0,  # ascending game_seq
            ts_value is None,  # timestamp events before no-timestamp
            ts_value or 0.0,  # ascending timestamp
            read_order,  # stable tiebreaker
        )

    all_events.sort(key=sort_key)

    # Write merged file
    merged_path = game_dir / "game.jsonl"
    with open(merged_path, "w") as f:
        for _, _, _, line in all_events:
            f.write(line + "\n")
