"""The terminal is an ordinary read-only client, even when input or output stops."""

import curses
import json
import sys
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx2
import pytest

from magebench.cli import watch


@pytest.fixture
def board():
    return {
        "gameId": str(uuid4()),
        "status": "running",
        "names": ["Alpha", "Bravo"],
        "turn": 5,
        "gameSeq": 71,
        "phase": "COMBAT",
        "step": "DECLARE_BLOCKERS",
        "activePlayer": "Alpha",
        "stack": [
            {"name": "Lightning Bolt", "owner": "Alpha", "targets": ["Bravo"]},
            {"name": "Emancipation Angel", "ability_text": "Return a permanent."},
        ],
        "players": [
            {
                "name": name,
                "life": 13,
                "libraryCount": 43,
                "deciding": name == "Bravo",
                "handCount": 2,
                "hand": [{"name": "Forest"}, {"name": "Forest"}],
                "battlefield": [{"name": "Grizzly Bears", "power": "2", "toughness": "2", "tapped": True}],
            }
            for name in ("Alpha", "Bravo")
        ],
        "events": [
            {"type": "game_action", "message": "Alpha casts Fire &amp; Ice"},
            {"type": "player_chat", "from": "Bravo", "message": "Hi\n\x1b[2J\x07&#27; <player>"},
        ],
    }


def test_live_board_with_chat_and_stack(board):
    output = "\n".join(watch.board_lines(board))
    assert "Turn 5  Combat / Declare Blockers  #71" in output
    assert "Active: Alpha    Deciding: Bravo" in output
    assert "Stack: Lightning Bolt (Alpha) -> Bravo" in output
    assert "Emancipation Angel - Return a permanent." in output
    assert "13 life" in output
    assert "Hand (2): 2x Forest" in output
    assert "Field: Grizzly Bears 2/2 (tapped)" in output
    assert "Bravo> Hi  [2J &#27; <player>" in output
    assert output.index("Bravo>") < output.index("Alpha casts Fire & Ice")
    assert "\x1b" not in output
    assert "\x07" not in output


def test_opening_without_priority_and_result_without_board(board):
    opening = dict(board, activePlayer="", priorityPlayer="", phase="", step="", stack=[])
    assert "Active: -    Deciding: Bravo" in watch.board_lines(opening)
    assert "Stack: empty" in watch.board_lines(opening)
    failed = {"gameId": board["gameId"], "names": board["names"], "status": "failed", "error": "bad deck"}
    assert watch.board_lines(failed) == [f"FAILED  {board['gameId'][:8]}  bad deck", "Alpha vs Bravo"]


@pytest.mark.parametrize(
    ("status", "winner", "expected"),
    [
        ("completed", "Bravo", "Winner: Bravo"),
        ("completed", None, "Draw"),
        ("cancelled", None, "CANCELLED"),
        ("failed", None, "lost observer"),
    ],
)
def test_follow_through_final_board(board, status, winner, expected, monkeypatch, capsys):
    replies = iter([board, board, dict(board, status=status, winner=winner, error="lost observer", gameSeq=100)])
    monkeypatch.setattr(watch.time, "sleep", Mock())

    def poll(request):
        assert request.method == "GET"
        assert request.url.path == f"/watch/{board['gameId']}/api/state"
        return httpx2.Response(200, json=next(replies))

    with httpx2.Client(base_url="http://127.0.0.1", transport=httpx2.MockTransport(poll)) as client:
        final = watch._follow(client, UUID(board["gameId"]), once=False)
    assert capsys.readouterr().out.count("RUNNING") == 1
    assert expected in final[0]
    assert "#100" in final[1]
    assert "Deciding:" not in "\n".join(final)


def test_list_and_reattach_use_only_the_watch_credential(tmp_path, monkeypatch, board, capsys):
    (tmp_path / "watch.json").write_text(json.dumps({"url": "http://127.0.0.1:8000", "token": "viewer"}))
    games = [board, dict(board, gameId=str(uuid4()), names=["Charlie", "Delta"])]
    calls = []
    client = httpx2.Client

    def respond(request):
        calls.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer viewer"
        if request.url.path == "/watch":
            return httpx2.Response(200, json=games)
        return httpx2.Response(200, json=board)

    def connect(**kwargs):
        assert kwargs["trust_env"] is False
        return client(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr(watch.httpx2, "Client", connect)
    monkeypatch.setattr(sys, "argv", ["mage-watch", str(tmp_path)])
    watch.main()
    listing = capsys.readouterr().out
    for game in games:
        assert game["gameId"] in listing
        assert " vs ".join(game["names"]) in listing
    assert "viewer" not in listing
    monkeypatch.setattr(sys, "argv", ["mage-watch", str(tmp_path), board["gameId"], "--once"])
    for seq in (71, 92):
        board["gameSeq"] = seq
        watch.main()
        assert f"#{seq}" in capsys.readouterr().out
    assert calls == [("GET", "/watch"), *[("GET", f"/watch/{board['gameId']}/api/state")] * 2]


def test_scroll_resize_and_quit_without_touching_game(board, monkeypatch):
    monkeypatch.setattr(watch.time, "monotonic", lambda: 0)
    screen = Mock()
    screen.getmaxyx.side_effect = [(1, 1), (4, 16), (4, 16), (8, 24), (8, 24)]
    screen.getch.side_effect = [curses.KEY_RESIZE, curses.KEY_DOWN, ord("j"), curses.KEY_UP, ord("q")]
    client = Mock(spec=httpx2.Client)
    client.get.return_value.raise_for_status.return_value.json.return_value = board
    result = watch._follow(client, UUID(board["gameId"]), once=False, screen=screen)
    assert result == []
    assert screen.refresh.call_count == 5
    assert screen.addnstr.call_args_list[0].args[2].startswith("RUNNING")
    assert not screen.addnstr.call_args_list[4].args[2].startswith("RUNNING")
    for call in screen.addnstr.call_args_list:
        y, x, _, limit, _ = call.args
        assert x == 0
        assert y < (4 if limit == 15 else 8)
        assert limit in {15, 23}
    assert [call[0] for call in client.method_calls] == ["get"]


def test_result_stays_visible_after_leaving_small_terminal(board, monkeypatch):
    client = Mock(spec=httpx2.Client)
    client.get.return_value.raise_for_status.return_value.json.return_value = dict(board, status="cancelled")
    monkeypatch.setattr(curses, "curs_set", Mock())
    final = watch._interactive(Mock(), client, UUID(board["gameId"]))
    assert final[-1].startswith("CANCELLED")


def test_no_control_credential_substitution(tmp_path, monkeypatch, capsys):
    (tmp_path / "service.json").write_text(json.dumps({"url": "http://127.0.0.1:8000", "token": "operator"}))
    monkeypatch.setattr(sys, "argv", ["mage-watch", str(tmp_path)])
    with pytest.raises(SystemExit) as error:
        watch.main()
    assert error.value.code == 1
    assert "watch.json" in capsys.readouterr().err
