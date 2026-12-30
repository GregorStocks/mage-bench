"""List local XMage tables or follow one through the service's read-only watch API."""

from __future__ import annotations

import argparse
import curses
import html
import json
import shlex
import sys
import textwrap
import time
from collections import Counter
from pathlib import Path
from uuid import UUID

import httpx2

_POLL_SECONDS = 0.5
_TERMINAL = {"completed", "cancelled", "failed"}


def _plain(text: str) -> str:
    """Names and chat are untrusted, including when stdout is piped."""
    return "".join(char if char.isprintable() else " " for char in text)


def _card(card: dict) -> str:
    label: str = card["name"]
    if "power" in card:
        label += f" {card['power']}/{card['toughness']}"
    if card.get("tapped"):
        label += " (tapped)"
    return label


def _cards(cards: list[dict]) -> str:
    counts = Counter(_card(card) for card in cards)
    return ", ".join(f"{count}x {name}" if count > 1 else name for name, count in counts.items())


def _stack_item(card: dict) -> str:
    label: str = card["name"]
    if "owner" in card:
        label += f" ({card['owner']})"
    if "targets" in card:
        label += " -> " + ", ".join(card["targets"])
    if "ability_text" in card:
        label += " - " + html.unescape(card["ability_text"])
    return label


def _event(event: dict) -> str:
    if event["type"] == "player_chat":
        return f"{event['from']}> {event['message']}"
    return html.unescape(event["message"])


def board_lines(state: dict) -> list[str]:
    """The same text drives the scrollable terminal and plain output."""
    status = state["status"]
    title = f"{status.upper()}  {state['gameId'][:8]}"
    if status == "completed":
        title += "  Draw" if state["winner"] is None else f"  Winner: {state['winner']}"
    elif status == "failed":
        title += f"  {state['error']}"
    elif status not in {"starting", "running", "closing", "cancelled"}:
        raise ValueError(f"Unknown game status {status!r}")
    lines = [title]
    if "players" not in state and status in {"starting", "closing", "cancelled", "failed"}:
        return [_plain(title), _plain(" vs ".join(state["names"]))]

    phase = list(dict.fromkeys(s.replace("_", " ").title() for s in (state["phase"], state["step"]) if s))
    stage = " / ".join(phase) if phase else "Opening"
    lines.append(f"Turn {state['turn']}  {stage}  #{state['gameSeq']}")
    if status == "running":
        deciding = [p["name"] for p in state["players"] if p["deciding"]]
        active = state["activePlayer"]
        lines.append(f"Active: {active if active else '-'}    Deciding: {', '.join(deciding) if deciding else '-'}")
    stack = [_stack_item(card) for card in state["stack"]]
    if stack:
        lines.append("Stack: " + stack[0])
        lines.extend(f"       {item}" for item in stack[1:])
    else:
        lines.append("Stack: empty")
    for player in state["players"]:
        name = player["name"]
        lines.append(f"{name}    {player['life']} life    {player['libraryCount']} library")
        hand = _cards(player["hand"])
        lines.append(f"  Hand ({player['handCount']}): " + (hand if hand else "-"))
        field = _cards(player["battlefield"])
        lines.append(f"  Field: {field if field else 'empty'}")
    if state["events"]:
        lines.append("Recent (newest first)")
        lines.extend(f"  {_event(event)}" for event in reversed(state["events"]))
    return [_plain(line) for line in lines]


def _draw(screen: curses.window, lines: list[str], offset: int) -> int:
    height, width = screen.getmaxyx()
    screen.erase()
    if width < 2 or height < 2:
        screen.refresh()
        return 0
    cols = width - 1
    rows = [part for line in lines for part in textwrap.wrap(line, width=cols)]
    page = height - 1
    offset = max(0, min(offset, len(rows) - page))
    for y, row in enumerate(rows[offset : offset + page]):
        screen.addnstr(y, 0, row, cols, curses.A_BOLD if y + offset == 0 else curses.A_NORMAL)
    footer = " q quit  j/k scroll "
    position = f" {offset + 1}-{min(offset + page, len(rows))}/{len(rows)} "
    if cols >= len(footer) + len(position):
        footer += position
    screen.addnstr(page, 0, footer, cols, curses.A_REVERSE)
    screen.refresh()
    return offset


def _follow(client: httpx2.Client, game_id: UUID, *, once: bool, screen: curses.window | None = None) -> list[str]:
    offset = 0
    previous = None
    while True:
        response = client.get(f"/watch/{game_id}/api/state").raise_for_status()
        state = response.json()
        lines = board_lines(state)
        if once or state["status"] in _TERMINAL:
            return lines
        if screen is None:
            if lines != previous:
                print("\n".join(lines), end="\n\n", flush=True)
                previous = lines
            time.sleep(_POLL_SECONDS)
            continue

        # Key repeats and resize events should not increase the poll rate.
        deadline = time.monotonic() + _POLL_SECONDS
        while (remaining := deadline - time.monotonic()) > 0:
            offset = _draw(screen, lines, offset)
            screen.timeout(int(remaining * 1000))
            key = screen.getch()
            if key == -1:
                break
            if key in (ord("q"), ord("Q")):
                return []
            if key in (ord("j"), curses.KEY_DOWN):
                offset += 1
            elif key in (ord("k"), curses.KEY_UP):
                offset -= 1
            elif key == curses.KEY_HOME:
                offset = 0


def _interactive(screen: curses.window, client: httpx2.Client, game_id: UUID) -> list[str]:
    curses.curs_set(0)
    lines = _follow(client, game_id, once=False, screen=screen)
    # Print the result last after leaving the alternate screen. Otherwise a
    # long battlefield or chat scrolls the outcome out of a small terminal.
    return lines[1:] + lines[:1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", type=Path, help="Service directory containing watch.json")
    parser.add_argument("game", type=UUID, nargs="?", help="Game ID to follow. Omit to list active games.")
    parser.add_argument("--once", action="store_true", help="Print the current board and exit")
    args = parser.parse_args()
    try:
        credentials = json.loads((args.service / "watch.json").read_text())
        with httpx2.Client(
            base_url=credentials["url"],
            headers={"Authorization": f"Bearer {credentials['token']}"},
            trust_env=False,
            timeout=8,
        ) as client:
            if args.game is None:
                games = client.get("/watch").raise_for_status().json()
                if not games:
                    print("No active games.")
                    return
                for game in games:
                    print(_plain(f"{game['gameId']}  {game['status']:<9}  {' vs '.join(game['names'])}"))
                print(f"\nFollow a game with uv run mage-watch {shlex.quote(str(args.service))} GAME_ID")
                return
            if args.once or not (sys.stdin.isatty() and sys.stdout.isatty()):
                lines = _follow(client, args.game, once=args.once)
            else:
                lines = curses.wrapper(_interactive, client, args.game)
            if lines:
                print("\n".join(lines))
    except KeyboardInterrupt:
        return
    except (OSError, httpx2.HTTPError) as error:
        parser.exit(1, f"mage-watch: {error}\n")
