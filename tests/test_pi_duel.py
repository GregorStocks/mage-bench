"""The prepared duel must have matching seats and no automatic follow-up spend."""

import json

import pytest

from magebench.cli.pi_duel import write_matchup
from magebench.orchestration.config import Config, InferenceRoute
from magebench.orchestration.docker_seat import _create_args
from magebench.orchestration.game_processes import _pilot_args
from magebench.orchestration.orchestrator import _schedule

IMAGE = "sha256:" + "a" * 64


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
