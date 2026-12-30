"""Tests for YouTube upload and related post-game analysis functions."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from magebench.common.youtube_upload import (
    YouTubeUploadError,
    _build_description,
    _build_title,
    upload_to_youtube,
)
from magebench.game.export_game import GameExportError, export_game
from magebench.orchestration.post_game_analysis import export_and_analyze


def _make_meta(players=None):
    """Build a minimal game_meta.json dict."""
    if players is None:
        players = [
            {
                "name": "Alice",
                "type": "pilot",
                "model": "openai/gpt-4",
                "decklist": ["SB: 1 [C15:49] Meren of Clan Nel Toth"],
            },
            {
                "name": "Bob",
                "type": "pilot",
                "model": "google/gemini-3-flash",
                "decklist": ["SB: 1 [C16:28] Atraxa, Praetors' Voice"],
            },
        ]
    return {
        "timestamp": "20260210_120000",
        "deck_type": "Variant Magic - Freeform Commander",
        "players": players,
    }


def test_build_title_basic():
    meta = _make_meta()
    title = _build_title(meta)
    assert "mage-bench" in title
    assert "Alice" in title
    assert "Meren of Clan Nel Toth" in title
    assert "Bob" in title
    assert "Atraxa, Praetors' Voice" in title


def test_build_title_truncates():
    """Title should be at most 100 chars."""
    players = [
        {
            "name": f"Player{i}",
            "decklist": [f"SB: 1 [C15:{i}] Very Long Commander Name Number {i}"],
            "type": "pilot",
        }
        for i in range(6)
    ]
    meta = _make_meta(players)
    title = _build_title(meta)
    assert len(title) <= 100


def test_build_title_no_commander():
    """Falls back to player name when no commander."""
    meta = _make_meta([{"name": "Alice", "type": "cpu", "decklist": []}])
    title = _build_title(meta)
    assert "Alice" in title


def test_build_title_non_commander_uses_deck_filename():
    """Non-commander formats should use deck filename, not sideboard card."""
    meta = {
        "timestamp": "20260210_120000",
        "deck_type": "Constructed - Legacy",
        "players": [
            {
                "name": "Alice",
                "type": "pilot",
                "model": "openai/gpt-4",
                "deck_path": "Mage.Client/release/sample-decks/Legacy/Izzet-Delver.dck",
                "decklist": ["SB: 1 [MH2:52] Subtlety"],
            },
            {
                "name": "Bob",
                "type": "pilot",
                "model": "google/gemini-3-flash",
                "deck_path": "Mage.Client/release/sample-decks/Legacy/Eldrazi-Stompy.dck",
                "decklist": ["SB: 1 [BFZ:15] Ulamog, the Ceaseless Hunger"],
            },
        ],
    }
    title = _build_title(meta)
    assert "Izzet Delver" in title
    assert "Eldrazi Stompy" in title
    # Should NOT contain sideboard card names
    assert "Subtlety" not in title
    assert "Ulamog" not in title


def test_build_description():
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir) / "game_20260210_120000"
        game_dir.mkdir()
        meta = _make_meta()
        desc = _build_description(meta, game_dir)
        assert desc == "\n".join(
            [
                "AI models play Commander (Magic: The Gathering) via mage-bench.",
                "",
                "Alice playing Meren of Clan Nel Toth (openai/gpt-4)",
                "Bob playing Atraxa, Praetors' Voice (google/gemini-3-flash)",
                "",
                "Replay this game:",
                "https://mage-bench.com/games/game_20260210_120000",
                "",
                "https://mage-bench.com",
            ]
        )


def test_export_game_wraps_operational_errors():
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir) / "game_20260210_120000"
        website_games_dir = Path(tmpdir) / "website" / "public" / "games"

        with (
            patch(
                "magebench.game.export_game.build_export",
                side_effect=AssertionError("missing game_type"),
            ),
            pytest.raises(GameExportError, match="missing game_type"),
        ):
            export_game(game_dir, website_games_dir)


def test_upload_to_youtube_wraps_operational_errors():
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir) / "game_20260210_120000"
        game_dir.mkdir()
        (game_dir / "recording.mov").write_bytes(b"movie")

        with (
            patch(
                "magebench.common.youtube_upload._get_authenticated_service",
                side_effect=FileNotFoundError("missing client secrets"),
            ),
            pytest.raises(YouTubeUploadError, match="missing client secrets"),
        ):
            upload_to_youtube(game_dir)


def test_export_preserves_historical_recording_without_upload(tmp_path, monkeypatch):
    game_dir = tmp_path / "game_20260210_120000"
    game_dir.mkdir()
    recording = game_dir / "recording.mov"
    recording.write_bytes(b"movie")
    meta = game_dir / "game_meta.json"
    meta.write_text(json.dumps({"youtube_url": "https://youtu.be/abc"}))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    export = tmp_path / "game.json"
    export.write_text("{}")
    with (
        patch("magebench.common.youtube_upload.upload_to_youtube") as upload,
        patch("magebench.orchestration.post_game_analysis._export_game", return_value=export),
    ):
        assert export_and_analyze(game_dir, tmp_path) == 0.0
    upload.assert_not_called()
    assert recording.read_bytes() == b"movie"
    assert json.loads(meta.read_text())["youtube_url"] == "https://youtu.be/abc"
    assert (tmp_path / "website/public/games/game.json").read_text() == "{}"


def test_export_propagates_failure(tmp_path):
    with (
        patch("magebench.orchestration.post_game_analysis._export_game", side_effect=GameExportError("missing events")),
        pytest.raises(GameExportError, match="missing events"),
    ):
        export_and_analyze(tmp_path, tmp_path)
