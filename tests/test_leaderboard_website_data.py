"""Tests for leaderboard website-data orchestration."""

import json

import pytest

import magebench.leaderboard.common as common
import magebench.leaderboard.website_data as website_data


def test_copy_season_data_copies_authoritative_file(tmp_path):
    data_dir = tmp_path / "website" / "src" / "data"
    season_json = tmp_path / "data" / "season.json"
    season_json.parent.mkdir(parents=True)
    season_json.write_text(json.dumps({"current_season": 7, "phase": "regular-season"}))

    output_path = website_data.copy_season_data(data_dir=data_dir, season_json=season_json)

    assert output_path == data_dir / "season.json"
    assert json.loads(output_path.read_text()) == {
        "current_season": 7,
        "phase": "regular-season",
    }


def test_generate_all_website_data_copies_season_before_generating_outputs(tmp_path, monkeypatch):
    games_dir = tmp_path / "website" / "public" / "games"
    data_dir = tmp_path / "website" / "src" / "data"
    models_json = tmp_path / "puppeteer" / "models.json"
    season_json = tmp_path / "data" / "season.json"
    games_dir.mkdir(parents=True)
    models_json.parent.mkdir(parents=True)
    models_json.write_text(json.dumps({"models": []}))
    season_json.parent.mkdir(parents=True)
    season_json.write_text(json.dumps({"current_season": 3}))

    glob_game_files = common.glob_game_files

    def check_season(directory):
        assert json.loads((data_dir / "season.json").read_text()) == {"current_season": 3}
        return glob_game_files(directory)

    monkeypatch.setattr(common, "glob_game_files", check_season)
    website_data.generate_all_website_data(games_dir, data_dir, models_json, season_json)

    public_data = games_dir.parent / "data"
    assert json.loads((public_data / "benchmark-results-season-3.json").read_text())["totalGames"] == 0
    assert json.loads((data_dir / "benchmark-results.json").read_text())["availableSeasons"] == [3]
    assert json.loads((data_dir / "model-stats.json").read_text())["models"] == {}
    assert json.loads((data_dir / "internals-data.json").read_text())["games"] == []
    assert json.loads((data_dir / "blunder-internals.json").read_text())["runs"] == []


def test_generate_all_website_data_reports_invalid_export(tmp_path):
    games_dir = tmp_path / "games"
    games_dir.mkdir()
    (games_dir / "game_invalid.json5").write_text('{"version": 9}')
    models_json = tmp_path / "models.json"
    models_json.write_text(json.dumps({"models": []}))
    season_json = tmp_path / "season.json"
    season_json.write_text(json.dumps({"current_season": 2}))
    data_dir = tmp_path / "src" / "data"

    with pytest.raises(AssertionError, match=r"game_invalid\.json5"):
        website_data.generate_all_website_data(games_dir, data_dir, models_json, season_json)
    assert not (data_dir / "benchmark-results.json").exists()
