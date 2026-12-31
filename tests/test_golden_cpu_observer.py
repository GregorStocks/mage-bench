"""A table with no player clients must be observed before the CPUs can finish."""

import json

from magebench.game.export_game import build_export
from magebench.orchestration.config import Config, CpuPlayer
from magebench.orchestration.game_finalization import write_game_meta
from tests.golden_helpers import DECK_FILLER, DECK_TWO_LIONS, REPO_ROOT, assert_observer_log
from tests.golden_test_identities import golden_test


@golden_test("cpu_observer")
def test_cpu_observer(game_service, tmp_path):
    game_dir = tmp_path / "cpu_duel"
    config = Config(
        config_file=tmp_path / "cpu.json",
        game_type="Two Player Duel",
        deck_type="Constructed - Legacy",
        match_time_limit="NONE",
        match_buffer_time="NONE",
        custom_start_life=3,
        skip_init_shuffling=True,
        cpu_players=[
            CpuPlayer("Alpha", ai="COMPUTER_MAD", deck=DECK_TWO_LIONS),
            CpuPlayer("Bravo", ai="COMPUTER_MONTE_CARLO", deck=DECK_FILLER),
        ],
    )
    request = config.game_request(REPO_ROOT, game_dir)
    request.update(choosingPlayer="Alpha", timeoutSeconds=240)
    # Cancel as soon as start returns, with no bridge to concede or drain the game.
    # Both files must be final before another table can use the same connection.
    cancelled = tmp_path / "cpu_cancel"
    game_service.cancel(game_service.create({**request, "gameDir": str(cancelled)}))
    server_log = cancelled / "server_game_events.jsonl"
    observer_log = cancelled / "game_events.jsonl"
    before = (server_log.read_bytes(), observer_log.read_bytes())
    assert json.loads(before[0].splitlines()[-1])["type"] == "game_end"
    assert any(json.loads(line)["type"] == "state_snapshot" for line in before[1].splitlines())

    with game_service.play(request) as game:
        assert not game.seats
        assert game.xmage_game_id
        write_game_meta(game_dir, config, REPO_ROOT)

    assert (server_log.read_bytes(), observer_log.read_bytes()) == before
    events = assert_observer_log(game_dir)
    first_turn = next(row for row in events if "TURN 1 for " in row.get("message", ""))
    assert "Alpha" in first_turn["message"]
    views = [row for row in events if row["type"] == "state_snapshot"]
    hands = next(view["players"] for view in views if all(player["hand"] for player in view["players"]))
    cards = {player["name"]: {card["name"] for card in player["hand"]} for player in hands}
    assert cards == {"Alpha": {"Plains", "Savannah Lions"}, "Bravo": {"Mountain"}}

    assert not list(game_dir.glob("seat-*"))
    with (game_dir / "server_game_events.jsonl").open() as server:
        assert json.loads(server.readline())["players"] == [
            {"name": "Alpha", "ai_class": "mage.player.ai.ComputerPlayerControllableProxy"},
            {"name": "Bravo", "ai_class": "mage.player.ai.ComputerPlayerMCTS"},
        ]
    export = build_export(game_dir)
    assert game.winner == export.winner == "Alpha"
    assert [(p.harness.name, p.harness.version) for p in export.players] == [
        ("xmage-mad", "1.4.64"),
        ("xmage-monte-carlo", "1.4.64"),
    ]
    assert export.players[0].competitor_key != export.players[1].competitor_key
    assert all(p.model is p.inference is p.total_cost_usd is None for p in export.players)
    assert not export.llm_events and not export.decisions
