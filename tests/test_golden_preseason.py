"""Play a whole round against real XMage without model logins or network card lookups."""

import json
from contextlib import nullcontext

from magebench.cli import preseason
from magebench.game.game_exports import glob_game_export_paths, load_raw_game_export
from magebench.game.jumpstart import Card, HalfDeck
from tests.golden_test_identities import golden_test


@golden_test("preseason_order")
def test_preseason_order(game_service, tmp_path, monkeypatch):
    # Use cards from the offline golden pool. Keep both bots fast enough for four duels.
    # Seed 7 pairs C with A and B with D. Disjoint card pools let us
    # verify the actual dealt cards independently of the replay metadata.
    lions = [Card(10, "9ED", "41", "Savannah Lions"), Card(10, "M10", "230", "Plains")]
    mountains = [Card(20, "KLD", "261", "Mountain")]
    themes = [
        HalfDeck(name, 0, cards) for name, cards in zip("ABCD", [lions, mountains, lions, mountains], strict=True)
    ]
    seats = [{"type": "cpu", "name": name, "ai": "COMPUTER_MAD"} for name in ("Alpha", "Bravo")]
    monkeypatch.setattr(preseason, "load_jumpstart_themes", lambda _root: themes)
    monkeypatch.setattr(preseason, "_field", lambda _players: (seats, {}))
    monkeypatch.setattr(preseason, "benchmark_service", lambda *_args, **_kwargs: nullcontext(game_service))
    plan = preseason.schedule(["mad", "monte-carlo"], seed=7, rounds=1)
    (tmp_path / "schedule.json").write_text(json.dumps(plan))
    assert preseason.run(tmp_path) == 0, (tmp_path / "results.json").read_text()
    report = json.loads((tmp_path / "results.json").read_text())
    assert len(report["games"]) == 4
    assert report["pairings"][0]["failed"] == 0
    assert not glob_game_export_paths(tmp_path)
    replays = {game["id"]: game for game in map(load_raw_game_export, glob_game_export_paths(tmp_path / "exhibitions"))}
    assert len(replays) == 4
    for row, fixture in zip(report["games"], plan["games"], strict=True):
        replay = replays[row["id"]]
        assert replay["winner"] == row["winner"]
        assert not replay.get("tournament")
        assert {p["name"]: p["deck_name"] for p in replay["players"]} == {
            p["name"]: p["deck"].removesuffix(".dck") for p in fixture["players"]
        }
        hands = next(s["players"] for s in replay["snapshots"] if all(p["hand"] for p in s["players"]))
        for seat in fixture["players"]:
            hand = next(p["hand"] for p in hands if p["name"] == seat["name"])
            cards = {card["name"] for card in hand}
            if seat["deck"] == "B+D.dck":
                assert cards == {"Mountain"}
            else:
                assert cards <= {"Savannah Lions", "Plains"}
        opener = next(s["active_player"] for s in replay["snapshots"] if s["turn"] == 1 and s.get("active_player"))
        assert opener == fixture["startingPlayer"]
