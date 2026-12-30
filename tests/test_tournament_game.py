"""Tests for tournament game runner.

Unit tests for bracket generation, round naming, next-match finding,
result recording, and deck file writing.
"""

import json
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import magebench.cli.tournament_game as tournament_game
from magebench.game.export_game import GameExportError
from magebench.orchestration.batch_coordination import GameSession
from magebench.orchestration.config import Config
from magebench.orchestration.orchestrator import OrchestratorRunResult

# -- Bracket generation --


class TestGenerateBracket:
    def test_size_2(self):
        assert tournament_game.generate_bracket(2) == [(1, 2)]

    def test_size_4(self):
        bracket = tournament_game.generate_bracket(4)
        assert bracket == [(1, 4), (2, 3)]
        # Seeds 1 and 2 are on opposite sides
        assert bracket[0][0] == 1
        assert bracket[1][0] == 2

    def test_size_8(self):
        bracket = tournament_game.generate_bracket(8)
        assert bracket == [(1, 8), (4, 5), (2, 7), (3, 6)]
        # Top half: 1v8, 4v5; bottom half: 2v7, 3v6
        # 1 and 2 can only meet in the final
        top_seeds = {s for pair in bracket[:2] for s in pair}
        bottom_seeds = {s for pair in bracket[2:] for s in pair}
        assert 1 in top_seeds and 2 in bottom_seeds

    def test_size_16(self):
        bracket = tournament_game.generate_bracket(16)
        assert len(bracket) == 8
        # All seeds 1-16 appear exactly once
        all_seeds = [s for pair in bracket for s in pair]
        assert sorted(all_seeds) == list(range(1, 17))
        # Each match pairs a high seed with a low seed (sum = 17)
        for a, b in bracket:
            assert a + b == 17

    def test_non_power_of_2_fails(self):
        with pytest.raises(AssertionError, match="power of 2"):
            tournament_game.generate_bracket(6)

    def test_size_1_fails(self):
        with pytest.raises(AssertionError, match="power of 2"):
            tournament_game.generate_bracket(1)


# -- Round naming --


class TestRoundName:
    def test_finals(self):
        assert tournament_game.round_name(1) == "Finals"

    def test_semifinals(self):
        assert tournament_game.round_name(2) == "Semifinals"

    def test_quarterfinals(self):
        assert tournament_game.round_name(4) == "Quarterfinals"

    def test_round_of_16(self):
        assert tournament_game.round_name(8) == "Round of 16"


# -- Finding next match --


def _make_tournament(size: int, rounds: list | None = None) -> dict:
    """Create a minimal tournament dict for testing."""
    return {
        "size": size,
        "entrants": [{"seed": i + 1} for i in range(size)],
        "rounds": rounds or [],
    }


def _make_finished_tournament(size: int = 4) -> dict:
    """Create a completed tournament where the higher seed always wins."""
    tournament = {
        "season": 1,
        "size": size,
        "best_of": 3,
        "entrants": [{"seed": i + 1, "display_name": f"Seed {i + 1}"} for i in range(size)],
        "rounds": [],
    }
    game_num = 1
    while True:
        result = tournament_game.find_next_match(tournament)
        if result is None:
            break
        _, match = result
        winner = min(match["seed_a"], match["seed_b"])
        match["winner_seed"] = winner
        match["games"].append({"game_id": f"game_{game_num}", "winner_seed": winner})
        game_num += 1
    return tournament


class TestFindNextMatch:
    def test_empty_rounds_generates_round_1(self):
        t = _make_tournament(8)
        result = tournament_game.find_next_match(t)
        assert result is not None
        round_dict, match = result
        assert round_dict["round"] == 1
        assert round_dict["name"] == "Quarterfinals"
        assert len(round_dict["matches"]) == 4
        assert match["seed_a"] == 1
        assert match["seed_b"] == 8
        assert match["winner_seed"] is None
        # All rounds pre-generated (QF + SF + Finals for 8 players)
        assert len(t["rounds"]) == 3

    def test_partially_complete_round(self):
        t = _make_tournament(4)
        # Generate round 1 first
        tournament_game.find_next_match(t)
        # Complete first match
        t["rounds"][0]["matches"][0]["winner_seed"] = 1
        # Should return second match
        result = tournament_game.find_next_match(t)
        assert result is not None
        _, match = result
        assert match["match"] == 2
        assert match["seed_a"] == 2
        assert match["seed_b"] == 3

    def test_complete_round_generates_next(self):
        t = _make_tournament(4)
        tournament_game.find_next_match(t)
        # Complete both round 1 matches
        t["rounds"][0]["matches"][0]["winner_seed"] = 1  # 1 beats 4
        t["rounds"][0]["matches"][1]["winner_seed"] = 2  # 2 beats 3
        # Should generate round 2 (finals)
        result = tournament_game.find_next_match(t)
        assert result is not None
        round_dict, match = result
        assert round_dict["round"] == 2
        assert round_dict["name"] == "Finals"
        assert match["seed_a"] == 1
        assert match["seed_b"] == 2

    def test_tournament_complete(self):
        t = _make_tournament(2)
        tournament_game.find_next_match(t)
        # Complete the only match
        t["rounds"][0]["matches"][0]["winner_seed"] = 1
        result = tournament_game.find_next_match(t)
        assert result is None

    def test_8_player_full_bracket(self):
        t = _make_tournament(8)
        # Play through all 7 matches
        matches_played = 0
        while True:
            result = tournament_game.find_next_match(t)
            if result is None:
                break
            _, match = result
            # Higher seed (lower number) always wins
            winner = min(match["seed_a"], match["seed_b"])
            match["winner_seed"] = winner
            match["games"].append({"game_id": f"game_{matches_played}", "winner_seed": winner})
            matches_played += 1
        assert matches_played == 7
        # Seed 1 wins the tournament
        final = t["rounds"][-1]["matches"][0]
        assert final["winner_seed"] == 1


def test_get_tournament_champion_seed_requires_complete_bracket():
    tournament = _make_tournament(4)
    tournament_game.find_next_match(tournament)
    assert tournament_game.get_tournament_champion_seed(tournament) is None


def test_finalize_crowns_champion_and_enters_between_seasons(monkeypatch, tmp_path: Path, capsys):
    tournament = _make_finished_tournament()
    data_dir = tmp_path / "data"
    tournaments_dir = data_dir / "tournaments"
    tournaments_dir.mkdir(parents=True)
    tournament_path = tournaments_dir / "season-1.json"
    tournament_path.write_text(json.dumps(tournament, indent=2) + "\n")
    season_file = data_dir / "season.json"
    season_file.write_text(
        json.dumps(
            {
                "current_season": 1,
                "phase": tournament_game.TOURNAMENT_PHASE,
                "tournament": "data/tournaments/season-1.json",
            },
            indent=2,
        )
        + "\n"
    )

    monkeypatch.setattr(tournament_game, "_ROOT", tmp_path)
    monkeypatch.setattr(tournament_game, "_SEASON_FILE", season_file)

    assert tournament_game._finalize_completed_tournament_state(tournament, tournament_path) is True

    saved_tournament = json.loads(tournament_path.read_text())
    assert saved_tournament["champion_seed"] == 1
    assert saved_tournament["completed_at"]

    saved_season = json.loads(season_file.read_text())
    assert saved_season["current_season"] == 1
    assert saved_season["phase"] == tournament_game.BETWEEN_SEASONS_PHASE
    assert saved_season["tournament"] == "data/tournaments/season-1.json"

    output = capsys.readouterr().out
    assert "run 'make conclude-tournament'" in output
    assert "Tournament is complete! Champion: #1 Seed 1" in output


# -- Finding ready matches (parallel support) --


class TestFindReadyMatches:
    def test_empty_rounds_returns_all_first_round(self):
        t = _make_tournament(8)
        ready = tournament_game.find_ready_matches(t)
        assert len(ready) == 4
        seeds = [(r[1]["seed_a"], r[1]["seed_b"]) for r in ready]
        assert (1, 8) in seeds
        assert (4, 5) in seeds
        assert (2, 7) in seeds
        assert (3, 6) in seeds

    def test_partially_complete_round(self):
        t = _make_tournament(4)
        tournament_game.find_ready_matches(t)
        t["rounds"][0]["matches"][0]["winner_seed"] = 1
        ready = tournament_game.find_ready_matches(t)
        assert len(ready) == 1
        assert ready[0][1]["seed_a"] == 2
        assert ready[0][1]["seed_b"] == 3

    def test_round_complete_advances_to_next(self):
        t = _make_tournament(4)
        tournament_game.find_ready_matches(t)
        t["rounds"][0]["matches"][0]["winner_seed"] = 1
        t["rounds"][0]["matches"][1]["winner_seed"] = 2
        ready = tournament_game.find_ready_matches(t)
        assert len(ready) == 1
        assert ready[0][1]["seed_a"] == 1
        assert ready[0][1]["seed_b"] == 2

    def test_tournament_complete_returns_empty(self):
        t = _make_tournament(2)
        tournament_game.find_ready_matches(t)
        t["rounds"][0]["matches"][0]["winner_seed"] = 1
        ready = tournament_game.find_ready_matches(t)
        assert len(ready) == 0

    def test_all_round_matches_returned(self):
        """All 8 first-round matches in a 16-player bracket are returned."""
        t = _make_tournament(16)
        ready = tournament_game.find_ready_matches(t)
        assert len(ready) == 8

    def test_consistent_with_find_next_match(self):
        """First element of find_ready_matches matches find_next_match."""
        t = _make_tournament(8)
        ready = tournament_game.find_ready_matches(t)
        single = tournament_game.find_next_match(t)
        assert single is not None
        assert ready[0][1] is single[1]


# -- Deck file writing --


class TestWriteTournamentDeck:
    def test_writes_dck_file(self, tmp_path: Path):
        cards = ["1 [JMP:1] Serra Angel", "7 [JMP:2] Plains"]
        half_decks = ["Angels", "Cats"]
        rel_path = tournament_game.write_tournament_deck(tmp_path, 3, cards, half_decks)
        full_path = tmp_path / rel_path
        assert full_path.exists()
        content = full_path.read_text()
        assert "NAME:Angels + Cats" in content
        assert "1 [JMP:1] Serra Angel" in content
        assert "7 [JMP:2] Plains" in content

    def test_filename_contains_seed(self, tmp_path: Path):
        rel_path = tournament_game.write_tournament_deck(tmp_path, 5, ["1 [JMP:1] Card"], ["Pack"])
        assert "seed-5" in str(rel_path)

    def test_path_is_relative(self, tmp_path: Path):
        rel_path = tournament_game.write_tournament_deck(tmp_path, 1, ["1 [JMP:1] Card"], ["Pack"])
        assert not rel_path.is_absolute()


def test_tournament_config_sets_match_rules(tmp_path):
    tournament = {
        "entrants": [{"seed": i, "preset": f"model-{i}", "personality": "analyst"} for i in (1, 2)],
        "draft": {"decklists": {str(i): {"cards": ["1 [JMP:2] Plains"], "half_decks": ["Cats"]} for i in (1, 2)}},
    }
    path = tournament_game.build_game_config(tournament, 1, 2, tmp_path)
    config = json.loads(path.read_text())
    assert config["matchTimeLimit"] == "MIN__60"
    assert config["matchBufferTime"] == "NONE"
    assert config["customStartLife"] == 0


def test_load_match_wins_resumes_partial_series():
    """Recorded games should count toward the current best-of score."""
    match = {
        "seed_a": 1,
        "seed_b": 4,
        "games": [
            {"game_id": "g1", "winner_seed": 1},
            {"game_id": "g2", "winner_seed": 4},
            {"game_id": "g3", "winner_seed": 1},
        ],
    }
    assert tournament_game._load_match_wins(match, 1, 4) == {1: 2, 4: 1}


def test_make_runner_config_for_batch(tmp_path: Path):
    """Batch runner config should map one config file per game."""
    config_a = tmp_path / "a.json"
    config_b = tmp_path / "b.json"
    config_a.write_text("{}\n")
    config_b.write_text("{}\n")

    config = tournament_game._make_runner_config([config_a, config_b])
    assert config.config_file == config_a
    assert config.batch_config_files == [config_a, config_b]
    assert config.num_games == 2


def _results(*games: tuple[str, int | None]) -> OrchestratorRunResult:
    sessions = [
        GameSession(index, Path("/tmp") / game_id, Config(), completed=True, winner=str(seed) if seed else None)
        for index, (game_id, seed) in enumerate(games)
    ]
    return OrchestratorRunResult(sessions)


def test_run_games_uses_same_service_and_keeps_matchup_order(monkeypatch):
    service = MagicMock()
    run = MagicMock(return_value=_results(("game_1", 1), ("game_2", 7)))
    monkeypatch.setattr(tournament_game, "run_orchestrator", run)
    monkeypatch.setattr(tournament_game, "build_game_config", lambda _t, a, b, _root: Path(f"/tmp/{a}-vs-{b}.json"))
    result = tournament_game._run_games({"entrants": []}, [(1, 8), (2, 7)], service=service)
    assert result is run.return_value
    assert run.call_args.kwargs["service"] is service
    assert run.call_args.args[0].batch_config_files == [Path("/tmp/1-vs-8.json"), Path("/tmp/2-vs-7.json")]


def test_record_match_game_updates_series_and_finishes_match(monkeypatch, tmp_path: Path):
    tournament = {
        "entrants": [
            {"seed": 1, "display_name": "Alpha"},
            {"seed": 4, "display_name": "Beta"},
        ]
    }
    match = {
        "seed_a": 1,
        "seed_b": 4,
        "winner_seed": None,
        "games": [{"game_id": "existing", "winner_seed": 1}],
    }
    wins = {1: 1, 4: 0}
    tournament_path = tmp_path / "tournament.json"
    tournament_path.write_text("{}\n")
    exports: list[Path] = []

    monkeypatch.setattr(
        tournament_game,
        "export_and_analyze",
        lambda game_dir, *_args, **_kwargs: exports.append(game_dir),
    )

    finished = tournament_game._record_match_game(
        tournament,
        tournament_path,
        match,
        wins,
        2,
        {1: {"display_name": "Alpha"}, 4: {"display_name": "Beta"}},
        Path("/tmp/game_2"),
        1,
        "Game 2",
    )

    assert finished is True
    assert wins == {1: 2, 4: 0}
    assert match["winner_seed"] == 1
    assert [game["winner_seed"] for game in match["games"]] == [1, 1]
    assert exports == [Path("/tmp/game_2")]


def test_run_match_batch_resumes_partial_series(monkeypatch, tmp_path: Path):
    """A resumed match should continue from existing recorded wins."""
    tournament = {
        "best_of": 3,
        "entrants": [
            {"seed": 1, "display_name": "Alpha"},
            {"seed": 4, "display_name": "Beta"},
        ],
    }
    match = {
        "match": 1,
        "seed_a": 1,
        "seed_b": 4,
        "winner_seed": None,
        "games": [{"game_id": "existing", "winner_seed": 1}],
    }
    tournament_path = tmp_path / "tournament.json"
    tournament_path.write_text("{}\n")

    monkeypatch.setattr(
        tournament_game,
        "_run_games",
        lambda *_args, **_kwargs: _results(("game_2", 1)),
    )
    monkeypatch.setattr(tournament_game, "export_and_analyze", lambda *_args, **_kwargs: None)

    monkeypatch.setattr(tournament_game, "map_winner_to_seed", lambda name, *_: int(name))
    tournament_game._run_match_batch(
        tournament,
        tournament_path,
        [({"round": 1, "name": "Semifinals"}, match)],
        service=MagicMock(),
    )

    assert match["winner_seed"] == 1
    assert [game["winner_seed"] for game in match["games"]] == [1, 1]


def test_run_match_batch_plays_each_series_until_decided(monkeypatch, tmp_path: Path):
    tournament = {
        "best_of": 3,
        "entrants": [
            {"seed": 1, "display_name": "Alpha"},
            {"seed": 4, "display_name": "Beta"},
            {"seed": 2, "display_name": "Gamma"},
            {"seed": 3, "display_name": "Delta"},
        ],
    }
    batch = [
        (
            {"round": 1, "name": "Semifinals"},
            {"match": 1, "seed_a": 1, "seed_b": 4, "winner_seed": None, "games": []},
        ),
        (
            {"round": 1, "name": "Semifinals"},
            {"match": 2, "seed_a": 2, "seed_b": 3, "winner_seed": None, "games": []},
        ),
    ]
    tournament_path = tmp_path / "tournament.json"
    tournament_path.write_text("{}\n")
    results_by_call = [
        _results(("g1", 1), ("g2", 3)),
        _results(("g3", 1), ("g4", 3)),
    ]
    seen_matchups: list[list[tuple[int, int]]] = []

    runtime = MagicMock()

    def fake_run_games(_tournament, matchups, *, service):
        assert service is runtime
        seen_matchups.append(matchups)
        return results_by_call.pop(0)

    monkeypatch.setattr(tournament_game, "_run_games", fake_run_games)
    monkeypatch.setattr(tournament_game, "map_winner_to_seed", lambda name, *_: int(name))
    monkeypatch.setattr(tournament_game, "export_and_analyze", lambda *_args, **_kwargs: None)

    tournament_game._run_match_batch(
        tournament,
        tournament_path,
        batch,
        service=runtime,
    )

    assert seen_matchups == [[(1, 4), (2, 3)], [(1, 4), (2, 3)]]
    assert batch[0][1]["winner_seed"] == 1
    assert batch[1][1]["winner_seed"] == 3
    assert [game["winner_seed"] for game in batch[0][1]["games"]] == [1, 1]
    assert [game["winner_seed"] for game in batch[1][1]["games"]] == [3, 3]


def test_main_parallel_uses_batch_runner(monkeypatch, tmp_path):
    """Parallel tournament mode should batch matches onto one orchestrator run."""
    tournament = {
        "season": 1,
        "size": 4,
        "best_of": 3,
        "elimination": "single",
        "draft": {"decklists": {}},
        "rounds": [],
        "entrants": [],
    }
    ready = [
        (
            {"round": 1, "name": "Semifinals"},
            {"match": 1, "seed_a": 1, "seed_b": 4, "winner_seed": None, "games": []},
        ),
        (
            {"round": 1, "name": "Semifinals"},
            {"match": 2, "seed_a": 2, "seed_b": 3, "winner_seed": None, "games": []},
        ),
    ]
    run_match_batch = MagicMock()

    monkeypatch.setattr(
        tournament_game,
        "load_tournament",
        lambda _allowed_phases=None: (tournament, tmp_path / "tournament.json"),
    )
    service = MagicMock()
    start = MagicMock(return_value=nullcontext(service))
    monkeypatch.setattr(tournament_game, "benchmark_service", start)
    monkeypatch.setattr(tournament_game, "find_ready_matches", lambda _tournament: ready)
    monkeypatch.setattr(tournament_game, "_run_match_batch", run_match_batch)
    monkeypatch.setattr(tournament_game, "resolve_annotation_failures", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tournament_game, "generate_all_website_data", lambda: None)
    monkeypatch.setattr(sys, "argv", ["tournament_game.py", "--games", "2"])

    assert tournament_game.main() == 0
    run_match_batch.assert_called_once()
    assert run_match_batch.call_args.kwargs["service"] is service
    start.assert_called_once()
    assert start.call_args.kwargs == {"tables": 2, "agents_per_table": 2}


@pytest.mark.parametrize(
    ("failure", "message"),
    [("draw", "No winner"), ("pilot", "Pilot exited"), ("export", "could not export")],
)
def test_failed_or_drawn_game_never_awards_a_win(monkeypatch, tmp_path, failure, message):
    matches = [{"match": i, "seed_a": i, "seed_b": 5 - i, "winner_seed": None, "games": []} for i in (1, 2)]
    round_one = {"round": 1, "name": "Semifinals", "matches": matches}
    tournament = {
        "best_of": 1,
        "entrants": [{"seed": n, "display_name": str(n)} for n in range(1, 5)],
        "rounds": [round_one],
    }
    result = _results(("failed", 1 if failure == "export" else None), ("won", 3))
    if failure == "pilot":
        result.sessions[0].completed = False
        result.sessions[0].failure = "Pilot exited with code 4"
        result.exit_code = 1
    monkeypatch.setattr(tournament_game, "_run_games", MagicMock(return_value=result))
    monkeypatch.setattr(tournament_game, "map_winner_to_seed", lambda name, *_: int(name))
    export = MagicMock()
    if failure == "export":
        export.side_effect = [GameExportError("could not export"), 0.0]
    monkeypatch.setattr(tournament_game, "export_and_analyze", export)
    path = tmp_path / "season-3.json"
    with pytest.raises(RuntimeError, match=message):
        tournament_game._run_match_batch(
            tournament, path, [(round_one, match) for match in matches], service=MagicMock()
        )
    saved = json.loads(path.read_text())["rounds"][0]["matches"]
    assert saved[0]["games"] == []
    assert saved[0]["winner_seed"] is None
    assert saved[1]["winner_seed"] == 3
    assert saved[1]["games"] == [{"game_id": "won", "winner_seed": 3}]
    assert export.call_count == (2 if failure == "export" else 1)
    assert export.call_args.kwargs["tournament_id"] == "season-3"


def test_failed_export_leaves_series_and_bracket_unchanged(monkeypatch, tmp_path):
    match = {"games": [], "winner_seed": None}
    wins = {1: 0, 2: 0}
    path = tmp_path / "season-3.json"
    path.write_text("{}")
    monkeypatch.setattr(tournament_game, "export_and_analyze", MagicMock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        tournament_game._record_match_game({}, path, match, wins, 1, {}, tmp_path / "duel", 1, "Game 1")
    assert wins == {1: 0, 2: 0}
    assert match["games"] == []
    assert path.read_text() == "{}"
