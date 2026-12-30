"""A table with no player clients must be observed before the CPUs can finish."""

import json

from magebench.game.export_game import build_export
from magebench.game.harness_epoch import HARNESS_EPOCH
from tests.golden_helpers import DECK_FILLER, DECK_TWO_LIONS, assert_observer_log
from tests.golden_test_identities import golden_test


@golden_test("cpu_observer")
def test_cpu_observer(project_root, tmp_path, spectator_process):
    game_dir = tmp_path / "cpu_duel"
    game_dir.mkdir()
    game_type = "Two Player Duel"
    deck_type = "Constructed - Legacy"
    decks = {"Alpha": DECK_TWO_LIONS, "Bravo": DECK_FILLER}
    players = [{"type": "cpu", "name": name, "deck_path": deck} for name, deck in decks.items()]
    meta = {
        "harness_epoch": HARNESS_EPOCH,
        "season": 1,
        "game_type": game_type,
        "deck_type": deck_type,
        "players": players,
    }
    (game_dir / "game_meta.json").write_text(json.dumps(meta))
    config = {
        "gameType": game_type,
        "deckType": deck_type,
        "players": [{"type": "cpu", "name": name, "deck": str(project_root / deck)} for name, deck in decks.items()],
    }

    # Cancel as soon as start returns, with no bridge to concede or drain the game.
    # Both files must be final before another table can use the same connection.
    cancelled = tmp_path / "cpu_cancel"
    cancelled.mkdir()
    table = spectator_process.create_table(cancelled, config, "Alpha")
    try:
        spectator_process.start_match(cancelled, table)
    finally:
        spectator_process.finish_game(cancelled, table)
    server_log = cancelled / "server_game_events.jsonl"
    observer_log = cancelled / "game_events.jsonl"
    before = (server_log.read_bytes(), observer_log.read_bytes())
    assert json.loads(before[0].splitlines()[-1])["type"] == "game_end"
    assert any(json.loads(line)["type"] == "state_snapshot" for line in before[1].splitlines())

    table = spectator_process.create_table(game_dir, config, "Alpha")
    try:
        # Both seats are server bots. No player bridge exists to supply a game ID.
        spectator_process.start_match(game_dir, table)
        spectator_process.wait_for_game_end(game_dir, table)
    finally:
        spectator_process.finish_game(game_dir, table)

    assert (server_log.read_bytes(), observer_log.read_bytes()) == before
    events = assert_observer_log(game_dir)
    first_turn = next(row for row in events if "TURN 1 for " in row.get("message", ""))
    assert "Alpha" in first_turn["message"]
    views = [row for row in events if row["type"] == "state_snapshot"]
    hands = next(view["players"] for view in views if all(player["hand"] for player in view["players"]))
    cards = {player["name"]: {card["name"] for card in player["hand"]} for player in hands}
    assert cards == {"Alpha": {"Plains", "Savannah Lions"}, "Bravo": {"Mountain"}}

    assert build_export(game_dir).winner == "Alpha"
