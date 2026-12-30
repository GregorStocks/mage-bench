"""A table with no player clients must be observed before the CPUs can finish."""

import json

from magebench.game.export_game import build_export
from magebench.game.harness_epoch import HARNESS_EPOCH
from tests.golden_helpers import DECK_FILLER, DECK_TWO_LIONS, assert_observer_log, golden_request
from tests.golden_test_identities import golden_test


@golden_test("cpu_observer")
def test_cpu_observer(game_service, tmp_path):
    game_dir = tmp_path / "cpu_duel"
    decks = {"Alpha": DECK_TWO_LIONS, "Bravo": DECK_FILLER}
    request = golden_request(game_dir, decks, player_type="cpu")
    players = [{"type": "cpu", "name": name, "deck_path": deck} for name, deck in decks.items()]
    meta = {
        "harness_epoch": HARNESS_EPOCH,
        "season": 1,
        "game_type": request["gameType"],
        "deck_type": request["deckType"],
        "players": players,
    }
    # Cancel as soon as start returns, with no bridge to concede or drain the game.
    # Both files must be final before another table can use the same connection.
    cancelled = tmp_path / "cpu_cancel"
    game_service.cancel(game_service.create(golden_request(cancelled, decks, player_type="cpu")))
    server_log = cancelled / "server_game_events.jsonl"
    observer_log = cancelled / "game_events.jsonl"
    before = (server_log.read_bytes(), observer_log.read_bytes())
    assert json.loads(before[0].splitlines()[-1])["type"] == "game_end"
    assert any(json.loads(line)["type"] == "state_snapshot" for line in before[1].splitlines())

    with game_service.play(request) as game:
        assert not game.seats
        assert game.xmage_game_id
        (game_dir / "game_meta.json").write_text(json.dumps(meta))

    assert (server_log.read_bytes(), observer_log.read_bytes()) == before
    events = assert_observer_log(game_dir)
    first_turn = next(row for row in events if "TURN 1 for " in row.get("message", ""))
    assert "Alpha" in first_turn["message"]
    views = [row for row in events if row["type"] == "state_snapshot"]
    hands = next(view["players"] for view in views if all(player["hand"] for player in view["players"]))
    cards = {player["name"]: {card["name"] for card in player["hand"]} for player in hands}
    assert cards == {"Alpha": {"Plains", "Savannah Lions"}, "Bravo": {"Mountain"}}

    assert build_export(game_dir).winner == "Alpha"
