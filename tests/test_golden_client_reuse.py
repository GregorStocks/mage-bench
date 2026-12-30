"""Cancel successive games on a live service and check the next seat's first view."""

import json
from urllib.parse import urlsplit

import psutil
import pytest

from tests.golden_helpers import DECK_BOLT_AND_BURN, DECK_FILLER, BridgeSession, assert_seat_log, golden_request
from tests.golden_test_identities import golden_test


class CancelledGameError(Exception):
    pass


def _check_mulligan(bridge: BridgeSession, player: str, choices: list[dict]) -> None:
    """The next pending action in choose_action must carry fresh, private card text."""
    target = next(choice["id"] for choice in choices if choice["name"] == player)
    opening = bridge.execute_tool("choose_action", {"choice": target})
    assert opening.data["success"] and opening.data["action_pending"]
    assert "Mulligan" in opening.text and "- Lightning Bolt {R}:" in opening.text
    assert [entry["name"] for entry in opening.data["board"] if "hand" in entry] == [player]

    cursor = {"board_cursor": opening.data["board_cursor"]}
    repeated = bridge.execute_tool("get_action_choices", cursor)
    assert repeated.data["board_unchanged"] and "board" not in repeated.data
    assert f"{player}: 20hp hand=7" in repeated.text
    assert "## Card Reference" not in repeated.text

    reset = bridge.execute_tool("get_action_choices", meta={"reset_card_references": True})
    assert reset.text == opening.text


@golden_test("client_reuse")
def test_client_reuse_after_cancellation(game_service, tmp_path):
    """Release immediately, then interrupt games at the starting player and mulligan decisions."""
    service = psutil.Process(game_service.pid)
    workers = set(service.children())
    assert workers
    ports = {}
    endpoints = set()
    previous_logs = {}

    def interrupt(game, decks, player, case):
        assert [seat.name for seat in game.seats] == list(decks)
        for seat in game.seats:
            # A worker need not get the same table twice. Each login must
            # keep its process and listener but never reuse an endpoint.
            port = urlsplit(seat.endpoint).port
            assert ports.setdefault(seat.login, port) == port
            assert seat.endpoint not in endpoints
            endpoints.add(seat.endpoint)
        if case != "ready":
            bridge = BridgeSession(game.seats[0].endpoint)
            opening = bridge.execute_tool("pass_priority")
            assert opening.data["stop_reason"] == "non_priority_action"
            assert opening.data["game_seq"] == 1
            assert player in opening.text and "## Decision" in opening.text
            if case in ("two", "three"):
                _check_mulligan(bridge, player, opening.data["choices"])
        raise CancelledGameError

    for case in ("ready", "one", "two", "three"):
        game_dir = tmp_path / case
        player = f"Pilot_{case}"
        decks = {player: DECK_BOLT_AND_BURN, f"Other_{case}": DECK_FILLER}
        request = golden_request(game_dir, decks, player_type="agent")
        with pytest.raises(CancelledGameError) as cancelled, game_service.play(request) as game:
            interrupt(game, decks, player, case)

        assert not getattr(cancelled.value, "__notes__", ())
        assert set(service.children()) == workers
        end = json.loads((game_dir / "server_game_events.jsonl").read_text().splitlines()[-1])
        assert end["type"] == "game_end"
        assert end["winner"] is None
        assert end["cancelled"] is True
        for path, content in previous_logs.items():
            assert path.read_bytes() == content, f"Late write to {path} after cancellation"
        for seat in ("seat-0", "seat-1"):
            assert_seat_log(game_dir / f"{seat}.jsonl", game)
            for suffix in (".jsonl", "-final.json"):
                path = game_dir / f"{seat}{suffix}"
                previous_logs[path] = path.read_bytes()
        for name in ("game_events.jsonl", "server_game_events.jsonl"):
            path = game_dir / name
            previous_logs[path] = path.read_bytes()
