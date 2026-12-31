"""The prepared duel must have matching seats and no automatic follow-up spend."""

import json
import shutil

import pytest

from magebench.cli.pi_duel import write_matchup
from magebench.game.game_exports import glob_game_export_paths
from magebench.leaderboard.common import glob_game_files, load_game_file
from magebench.leaderboard.matchmaker import _load_games_index
from magebench.orchestration.config import Config, InferenceRoute
from magebench.orchestration.docker_seat import _create_args
from magebench.orchestration.game_processes import _pilot_args
from magebench.orchestration.orchestrator import _schedule

IMAGE = "sha256:" + "a" * 64


def test_pi_exhibition_is_replay_only(project_root, tmp_path):
    games = project_root / "website/public/games"
    path = games / "exhibitions/game_20261231_080407.json5.gz"
    replay = load_game_file(path)
    assert replay.winner == "PiAgent" and replay.total_turns == 21
    assert len(replay.snapshots) == 375 and len(replay.decisions) == 165
    assert {p.name: p.life for p in replay.snapshots[-1].players} == {"PiAgent": 11, "Pilot": -2}
    assert [(p.name, p.type, p.tool_calls_ok, p.tool_calls_failed) for p in replay.players] == [
        ("Pilot", "pilot", 100, 1),
        ("PiAgent", "external", 91, 2),
    ]
    assert replay.blunder_script_version == 0 and replay.annotations == []
    assert replay.tournament is None
    assert not any(g.name.startswith(replay.id + ".") for g in glob_game_files(games))
    # Use the real directory layout without reading every historical game.
    (tmp_path / "exhibitions").mkdir()
    shutil.copyfile(path, tmp_path / "exhibitions" / path.name)
    assert glob_game_files(tmp_path) == []
    assert glob_game_export_paths(tmp_path) == []
    assert _load_games_index(tmp_path) == []
    # Moving the same Jumpstart file into the season directory would make it eligible.
    season_copy = tmp_path / path.name
    shutil.copyfile(path, season_copy)
    assert glob_game_files(tmp_path) == [season_copy]
    assert [g["id"] for g in _load_games_index(tmp_path)] == [replay.id]


def test_prepare_one_local_pi_duel(tmp_path, project_root, monkeypatch):
    path = write_matchup(tmp_path, IMAGE)
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-only")
    (session,) = _schedule(Config(config_file=path, log_dir=tmp_path), project_root)
    assert session.failure is None
    config = session.config
    assert config.skip_post_game_prompts
    assert not config.skip_init_shuffling
    pilot, pi = config.agents
    prompt, pilot_args = _pilot_args(pilot, project_root)
    assert pi.objective == prompt
    assert pi.inference == InferenceRoute(
        pilot.provider, pilot.model, pilot.openrouter_provider, pilot.reasoning_effort
    )
    assert pilot_args[pilot_args.index("--openrouter-provider") + 1] == "openai"
    container = _create_args(pi)
    assert "--pull=never" in container and IMAGE in container
    assert "--env=MAGEBENCH_REASONING_EFFORT=low" in container
    assert all("offline-only" not in arg for arg in container)
    game = config.game_request(project_root, session.game_dir)
    a, b = game["players"]
    assert a["deck"] == b["deck"] and a["tools"] == b["tools"]
    assert game["deckType"] == "Limited" and game["customStartLife"] == 0


@pytest.mark.parametrize(
    "settings",
    [
        {"provider": "openai"},
        {"openrouterProvider": None},
        {"openrouterProvider": " "},
    ],
)
def test_invalid_pilot_pin_fails_before_launch(tmp_path, settings):
    path = write_matchup(tmp_path, IMAGE)
    game = json.loads(path.read_text())
    game["players"][0].update(settings)
    path.write_text(json.dumps(game))
    with pytest.raises(ValueError, match=r"[Oo]pen[Rr]outer"):
        Config(config_file=path).load_config()
