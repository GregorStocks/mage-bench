"""Exercise the real benchmark runner against the suite's warm Java service."""

import json
from pathlib import Path

import pytest

from magebench.game.export_game import export_game
from magebench.game.game_exports import load_raw_game_export
from magebench.orchestration.config import Config
from magebench.orchestration.game_service import GameService
from magebench.orchestration.orchestrator import run_orchestrator
from tests.golden_test_identities import get_golden_test_identity, golden_test


@golden_test("benchmark_replay")
def test_benchmark_replay(
    game_service: GameService, project_root: Path, request: pytest.FixtureRequest, tmp_path: Path, monkeypatch
) -> None:
    """Drive both assigned URLs from separate processes and export the closed game."""
    identity = get_golden_test_identity(request.node.obj)
    assert identity is not None
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"name": "pass_priority", "arguments": {}}]))
    config = tmp_path / "benchmark.json"
    config.write_text(
        json.dumps(
            {
                "skipPostGamePrompts": True,
                "skipInitShuffling": True,
                "gameType": "Two Player Duel",
                "matchTimeLimit": "NONE",
                "matchBufferTime": "NONE",
                "customStartLife": 0,
                "deckType": "Constructed - Legacy",
                "players": [
                    {
                        "name": identity.player_a_name,
                        "type": "replay",
                        "deck": "tests/decks/two_savannah_lions.dck",
                        "script": str(script),
                    },
                    {
                        "name": identity.player_b_name,
                        "type": "sleepwalker",
                        "deck": "tests/decks/filler_opponent.dck",
                    },
                ],
            }
        )
    )

    result = run_orchestrator(
        Config(config_file=config, log_dir=tmp_path / identity.case_id), project_root, service=game_service
    )
    assert result.exit_code == 0, result.failures
    (game,) = result.sessions
    assert game.completed and game.winner == identity.player_b_name
    assert (game.game_dir / f"{identity.player_a_name}_golden_prompt.json").is_file()
    merged = [json.loads(line) for line in (game.game_dir / "game.jsonl").read_text().splitlines()]
    assert [e["player"] for e in merged if e["type"] == "game_end" and "player" in e] == [identity.player_a_name]
    assert sum(e["type"] == "game_over" for e in merged) == 1

    exported = load_raw_game_export(export_game(game.game_dir, tmp_path / "exports"))
    assert exported["winner"] == identity.player_b_name
    assert {p["name"] for p in exported["players"]} == {identity.player_a_name, identity.player_b_name}
    assert exported["snapshots"]
    assert any(e.get("tool") == "pass_priority" for e in exported["llm_events"])
    assert "/mcp/" not in json.dumps(exported)
