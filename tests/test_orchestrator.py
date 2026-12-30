"""Tests for orchestrator helper functions."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from magebench.orchestration.config import Config, PilotPlayer
from magebench.orchestration.game_finalization import (
    print_game_summary,
    run_git,
    write_error_log,
    write_game_meta,
)
from magebench.orchestration.orchestrator import (
    _check_regular_season_block,
    _missing_llm_api_keys,
    parse_args,
)


def test_missing_llm_api_keys_none():
    """No LLM players means no missing keys."""
    config = Config()
    assert _missing_llm_api_keys(config) == []


def test_missing_llm_api_keys_missing():
    """A pilot player with no API key set should produce an error."""
    config = Config()
    config.pilot_players = [PilotPlayer(name="ace", model="test/model")]
    with patch.dict("os.environ", {}, clear=True):
        errors = _missing_llm_api_keys(config)
    assert len(errors) == 1
    assert "ace" in errors[0]
    assert "(openrouter)" in errors[0]
    assert "required API key" in errors[0]


def test_missing_llm_api_keys_present():
    """A pilot player with the API key set should produce no error."""
    config = Config()
    config.pilot_players = [PilotPlayer(name="ace", model="test/model")]
    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}, clear=True):
        errors = _missing_llm_api_keys(config)
    assert errors == []


def test_missing_llm_api_keys_uses_provider_specific_env():
    """Configured providers should map to their provider-specific env vars."""
    config = Config()
    config.pilot_players = [
        PilotPlayer(
            name="ace",
            model="test/model",
            provider="openai",
        )
    ]
    with patch.dict("os.environ", {}, clear=True):
        errors = _missing_llm_api_keys(config)
    assert len(errors) == 1
    assert "(openai)" in errors[0]
    assert "required API key" in errors[0]
    assert "OPENAI_API_KEY" not in errors[0]


def test_missing_llm_api_keys_reports_unknown_provider():
    """Unknown providers should fail closed instead of selecting a key env."""
    config = Config()
    config.pilot_players = [
        PilotPlayer(
            name="ace",
            model="test/model",
            provider="bogus",
        )
    ]
    with patch.dict("os.environ", {}, clear=True):
        errors = _missing_llm_api_keys(config)
    assert len(errors) == 1
    assert "Unknown LLM provider" in errors[0]
    assert "OPENAI_API_KEY" not in errors[0]


def test_parse_args_batch_manifest_sets_num_games(tmp_path: Path, monkeypatch):
    """Batch manifests should set num_games from the manifest length."""
    config_a = tmp_path / "a.json"
    config_b = tmp_path / "b.json"
    config_a.write_text("{}\n")
    config_b.write_text("{}\n")
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([str(config_a), str(config_b)]) + "\n")

    monkeypatch.setattr(
        sys,
        "argv",
        ["puppeteer", "--batch-config-manifest", str(manifest)],
    )

    config = parse_args()

    assert config.config_file == config_a
    assert config.batch_config_files == [config_a, config_b]
    assert config.num_games == 2


def test_parse_args_rejects_mismatched_batch_games(tmp_path: Path, monkeypatch):
    """Explicit --games must match the batch manifest length."""
    config_a = tmp_path / "a.json"
    config_b = tmp_path / "b.json"
    config_a.write_text("{}\n")
    config_b.write_text("{}\n")
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps([str(config_a), str(config_b)]) + "\n")

    monkeypatch.setattr(
        sys,
        "argv",
        ["puppeteer", "--games", "3", "--batch-config-manifest", str(manifest)],
    )

    with pytest.raises(AssertionError, match="must match batch config count"):
        parse_args()


def test_cli_requires_a_config_or_manifest(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["magebench"])
    with pytest.raises(SystemExit) as exc:
        parse_args()
    assert exc.value.code == 2
    assert "--config" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--observer", "--record", "--record=video.mov"])
def test_desktop_flags_are_retired(option, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["magebench", "--config", "duel.json", option])
    with pytest.raises(SystemExit) as exc:
        parse_args()
    assert exc.value.code == 2


def test_check_regular_season_block_allows_regular_season(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "season.json").write_text(json.dumps({"current_season": 2, "phase": "regular-season"}) + "\n")

    assert _check_regular_season_block(tmp_path) is None


def test_check_regular_season_block_blocks_between_seasons(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "season.json").write_text(json.dumps({"current_season": 2, "phase": "between-seasons"}) + "\n")

    message = _check_regular_season_block(tmp_path)
    assert message is not None
    assert "crowned a champion" in message


@pytest.mark.parametrize(("winner", "outcome"), [("Alice", "Winner: Alice"), (None, "Draw")])
def test_print_game_summary_uses_confirmed_outcome(tmp_path, winner, outcome, caplog):
    (tmp_path / "Alice_pilot.log").write_text("Game over: Bob won the game\n")
    (tmp_path / "game_events.jsonl").write_text('{"type":"game_over","message":"Bob wins"}\n')
    (tmp_path / "server_game_events.jsonl").write_text(json.dumps({"type": "game_end", "winner": winner}) + "\n")
    with caplog.at_level("INFO"):
        print_game_summary(tmp_path, winner)
    assert outcome in caplog.text
    assert "Bob" not in caplog.text


def test_print_game_summary_turns_and_actions(caplog):
    """Summary should show turn count and per-player action counts."""
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir)
        # The observer sees the second round while the server is on turn three.
        (game_dir / "game_events.jsonl").write_text('{"type":"state_snapshot","turn":2}\n')
        events = [
            json.dumps({"type": "turn_change", "turn": 1}),
            json.dumps({"type": "turn_change", "turn": 2}),
            json.dumps({"type": "turn_change", "turn": 3}),
            json.dumps({"type": "game_end", "winner": "Alice"}),
        ]
        (game_dir / "server_game_events.jsonl").write_text("\n".join(events) + "\n")
        # LLM JSONL with tool calls
        alice_llm = [
            json.dumps({"type": "game_start", "player": "Alice"}),
            json.dumps(
                {
                    "type": "llm_response",
                    "player": "Alice",
                    "tool_calls": [{"name": "pass_priority"}],
                }
            ),
            json.dumps(
                {
                    "type": "llm_response",
                    "player": "Alice",
                    "tool_calls": [
                        {"name": "get_action_choices"},
                        {"name": "choose_action"},
                    ],
                }
            ),
        ]
        (game_dir / "Alice_llm.jsonl").write_text("\n".join(alice_llm) + "\n")
        bob_llm = [
            json.dumps({"type": "game_start", "player": "Bob"}),
            json.dumps(
                {
                    "type": "llm_response",
                    "player": "Bob",
                    "tool_calls": [{"name": "pass_priority"}],
                }
            ),
        ]
        (game_dir / "Bob_llm.jsonl").write_text("\n".join(bob_llm) + "\n")
        # Cost files
        (game_dir / "Alice_cost.json").write_text(json.dumps({"cost_usd": 0.05}))
        (game_dir / "Bob_cost.json").write_text(json.dumps({"cost_usd": 0.03}))

        with caplog.at_level("INFO"):
            print_game_summary(game_dir, "Alice")

        output = caplog.text
        assert "Turns: 3" in output
        assert "Alice: $0.0500 (3 actions)" in output
        assert "Bob: $0.0300 (1 actions)" in output
        assert "Total: $0.0800" in output


def test_write_error_log_combines():
    """Should combine per-player error logs into errors.log."""
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir)
        (game_dir / "alice_errors.log").write_text("Error on turn 3\nBad mana\n")
        (game_dir / "bob_errors.log").write_text("Timeout\n")

        write_error_log(game_dir)

        error_log = game_dir / "errors.log"
        assert error_log.exists()
        content = error_log.read_text()
        assert "[alice_errors] Error on turn 3" in content
        assert "[alice_errors] Bad mana" in content
        assert "[bob_errors] Timeout" in content


def test_write_error_log_empty():
    """Should write 'No errors detected.' when no error logs exist."""
    with tempfile.TemporaryDirectory() as tmpdir:
        game_dir = Path(tmpdir)
        write_error_log(game_dir)

        error_log = game_dir / "errors.log"
        assert error_log.exists()
        assert "No errors detected" in error_log.read_text()


def test_git_returns_output():
    """Should return stripped stdout from a successful git command."""
    completed = subprocess.CompletedProcess(
        args=["git", "rev-parse", "--abbrev-ref", "HEAD"],
        returncode=0,
        stdout="  main\n",
        stderr="",
    )
    with patch(
        "magebench.orchestration.game_finalization.subprocess.run",
        return_value=completed,
    ) as mock:
        result = run_git("rev-parse --abbrev-ref HEAD", Path("/fake"))
    assert result == "main"
    mock.assert_called_once_with(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=Path("/fake"),
        check=True,
        capture_output=True,
        text=True,
    )


def test_git_raises_on_failure():
    """Git failures should surface immediately."""
    with (
        patch(
            "magebench.orchestration.game_finalization.subprocess.run",
            side_effect=subprocess.CalledProcessError(
                1,
                ["git", "rev-parse", "HEAD"],
                stderr="fatal: not a git repository",
            ),
        ),
        pytest.raises(RuntimeError, match="fatal: not a git repository"),
    ):
        run_git("rev-parse HEAD", Path("/fake"))


def test_write_game_meta_raises_on_missing_deck(tmp_path: Path):
    """Declared deck paths should fail fast if the file is missing."""
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "season.json").write_text(json.dumps({"current_season": 7}))
    config_file = tmp_path / "config.json"
    config_file.write_text("{}\n")

    config = Config(
        config_file=config_file,
        timestamp="20260312_010203",
        game_type="Two Player Duel",
        deck_type="Constructed - Legacy",
    )
    config.pilot_players = [PilotPlayer(name="ace", deck="missing.dck", model="test/model")]

    with pytest.raises(FileNotFoundError):
        write_game_meta(game_dir, config, tmp_path)


@pytest.mark.parametrize(
    ("game_type", "deck_type", "message"),
    [
        ("", "Variant Magic - Freeform Commander", "non-empty config\\.game_type"),
        ("Commander Free For All", "", "non-empty config\\.deck_type"),
    ],
)
def test_write_game_meta_requires_non_empty_format_fields(
    tmp_path: Path,
    game_type: str,
    deck_type: str,
    message: str,
):
    """Missing format metadata should fail before writing an invalid game_meta."""
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "season.json").write_text(json.dumps({"current_season": 7}))
    config_file = tmp_path / "config.json"
    config_file.write_text("{}\n")

    config = Config(
        config_file=config_file,
        timestamp="20260312_010203",
        game_type=game_type,
        deck_type=deck_type,
    )

    with pytest.raises(AssertionError, match=message):
        write_game_meta(game_dir, config, tmp_path)
