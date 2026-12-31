"""Exercise the public identity from live config through typed and indexed exports."""

import json
from dataclasses import replace
from pathlib import Path

import fastjsonschema
import pytest

from magebench.cli.pi_duel import write_matchup
from magebench.game.competitors import Harness, Inference, competitor_key
from magebench.game.game_export_types import game_export_to_jsonable, require_game_export
from magebench.game.game_exports import load_raw_game_export
from magebench.game.presets import load_presets, resolve_harness
from magebench.leaderboard.matchmaker import _load_games_index
from magebench.orchestration.config import Config, CpuPlayer
from magebench.orchestration.game_finalization import write_game_meta
from magebench.pilot.pilot import MAX_TOKENS

ROOT = Path(__file__).resolve().parents[1]
EXHIBITION = ROOT / "website/public/games/exhibitions/game_20261231_080407.json5.gz"
IMAGE = "sha256:" + "f" * 64
MODEL = "openai/gpt-5.4-nano"
TOOLS = ["get_game_state", "pass_priority"]
PI = Harness(name="pi", version="1.12.0", max_output_tokens=20000, native_tools=["read", "bash"])


def test_competitor_key_uses_playing_settings_independently_of_order():
    key = competitor_key(PI, MODEL, "low", TOOLS)
    assert key == competitor_key(replace(PI, native_tools=["bash", "read"]), MODEL, "low", TOOLS[::-1])
    variants = [
        (PI, "openai/other", "low", TOOLS),
        (PI, MODEL, "medium", TOOLS),
        (PI, MODEL, None, TOOLS),
        (PI, MODEL, "low", ["pass_priority"]),
        (replace(PI, name="other"), MODEL, "low", TOOLS),
        (replace(PI, version="1.13.0"), MODEL, "low", TOOLS),
        (replace(PI, max_output_tokens=1000), MODEL, "low", TOOLS),
        (replace(PI, native_tools=["read"]), MODEL, "low", TOOLS),
        (replace(PI, decision_timeout_seconds=12), MODEL, "low", TOOLS),
        (replace(PI, prompt_sha256="a" * 64), MODEL, "low", TOOLS),
    ]
    assert len({key, *(competitor_key(*args) for args in variants)}) == len(variants) + 1


def test_mixed_seat_metadata_matches_the_exhibition(tmp_path, project_root, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "never-publish-me")
    path = write_matchup(tmp_path, IMAGE)
    config = Config(config_file=path)
    config.load_config()
    config.cpu_players.append(CpuPlayer("Bot", ai="COMPUTER_MAD"))
    write_game_meta(tmp_path, config, project_root)
    raw = (tmp_path / "game_meta.json").read_text()
    assert "never-publish-me" not in raw + path.read_text()
    assert all(item not in raw for item in (IMAGE, "/opt/pi/player.mjs", '"command"', '"objective"'))
    pilot, pi, cpu = json.loads(raw)["players"]
    assert cpu["ai"] == "COMPUTER_MAD"
    assert cpu["harness"] == {"name": "xmage-mad", "version": "1.4.64"}
    assert cpu.keys().isdisjoint(("model", "reasoning_effort", "inference"))
    game = load_raw_game_export(EXHIBITION)
    for player, recorded in zip((pilot, pi), game["players"], strict=True):
        for field in ("name", "type", "model", "reasoning_effort", "harness", "inference"):
            assert player[field] == recorded[field]
        assert player["harness"]["max_output_tokens"] == MAX_TOKENS
        assert player["inference"] == {
            "provider": "openrouter",
            "openrouter_provider": "openai",
            "service_tier": "default",
            "billing": "api",
        }
    assert pilot["harness"]["name"] == "pilot"
    assert pi["harness"]["native_tools"] == ["read", "write", "edit", "bash"]
    assert game["players"][0]["competitor_key"] != game["players"][1]["competitor_key"]


@pytest.mark.parametrize("billing", ["subscription", "api"])
def test_access_survives_the_schema_typed_reader_and_game_index(tmp_path, billing):
    game = load_raw_game_export(EXHIBITION)
    pi = game["players"][1]
    key = pi["competitor_key"]
    pi["inference"] = {"provider": "openai", "billing": billing}
    if billing == "subscription":
        del pi["total_cost_usd"]
    schema = json.loads((ROOT / "src/magebench/game/game-export-v9.schema.json").read_text())
    fastjsonschema.compile(schema)(game)
    (tmp_path / "game_identity.json5").write_text(json.dumps(game))
    (entry,) = _load_games_index(tmp_path)
    assert entry["players"] == game["players"]
    player = require_game_export(game).players[1]
    assert player.inference == Inference(provider="openai", billing=billing)
    assert player.harness.name == "pi" and player.competitor_key == key
    assert game_export_to_jsonable(player) == pi


def test_old_pilots_retain_their_recorded_identity():
    raw = load_raw_game_export(ROOT / "website/public/games/game_20260210_074307.json5")
    historical = raw["players"]
    for p in require_game_export(raw).players:
        assert p.type == "pilot" and p.model
        assert p.harness is None and p.inference is None and p.competitor_key is None
        assert game_export_to_jsonable(p) == next(record for record in historical if record["name"] == p.name)


@pytest.mark.parametrize(
    "invalid",
    [
        {"inference": {"provider": "openai", "billing": "api", "api_key": "secret"}},
        {"harness": {"name": "pi", "version": "1.12.0", "env": {"SECRET": "secret"}}},
        {"harness": {"name": "pi", "version": "1.12.0", "native_tools": ["read", "read"]}},
        {"harness": {"name": "pi", "version": "1.12.0", "max_output_tokens": True}},
        {"inference": {"provider": "openai", "billing": "api", "openrouter_provider": "openai"}},
        {"inference": {"provider": "openrouter", "billing": "subscription"}},
        {
            "inference": {
                "provider": "openrouter",
                "billing": "api",
                "openrouter_provider": "openai",
                "service_tier": "default",
                "provider_order": ["other"],
            }
        },
    ],
)
def test_reject_nonpublic_or_invalid_identity(invalid):
    game = load_raw_game_export(EXHIBITION)
    game["players"][1].update(invalid)
    with pytest.raises(ValueError, match=r"public|distinct|positive|OpenRouter|pinned") as exc:
        require_game_export(game)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("missing", ["harness", "inference", "competitor_key"])
def test_no_partial_external_identity(missing):
    raw = load_raw_game_export(EXHIBITION)
    del raw["players"][1][missing]
    with pytest.raises(AssertionError):
        require_game_export(raw)


def test_reject_agent_trace_attributed_to_a_cpu():
    game = load_raw_game_export(EXHIBITION)
    harness = Harness(name="xmage-mad", version="1.4.64")
    game["players"][0] = {
        "name": game["players"][0]["name"],
        "type": "cpu",
        "harness": game_export_to_jsonable(harness),
        "competitor_key": competitor_key(harness, None, None, None),
        "tool_calls_ok": 0,
        "tool_calls_failed": 0,
        "thinking_time_secs": 0,
    }
    with pytest.raises(AssertionError, match="cannot have LLM events"):
        require_game_export(game)


def test_reject_key_for_different_effort():
    raw = load_raw_game_export(EXHIBITION)
    raw["players"][1]["reasoning_effort"] = "high"
    with pytest.raises(AssertionError, match="incorrect competitor_key"):
        require_game_export(raw)


def test_provider_preferences_are_distinct_from_a_pinned_upstream():
    route = Inference.api("openrouter", None, provider_order=["SambaNova", "Groq"], ignore_providers=["google"])
    assert game_export_to_jsonable(route) == {
        "provider": "openrouter",
        "billing": "api",
        "provider_order": ["SambaNova", "Groq"],
        "ignore_providers": ["google"],
    }
    assert Inference.api("openrouter", "OpenAI").service_tier == "default"


def test_presets_and_runtime_reject_unknown_or_misleading_routes(tmp_path):
    with pytest.raises(ValueError, match="Unknown harness"):
        resolve_harness("unregistered", load_presets(None))
    with pytest.raises(ValueError, match="public runner settings"):
        resolve_harness({"name": "example", "version": "1", "token": "secret"}, {})
    path = write_matchup(tmp_path, IMAGE)
    source = json.loads(path.read_text())
    del source["players"][1]["harness"]
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="requires a harness"):
        Config(config_file=path).load_config()
    source["players"][1]["harness"] = "pi"
    source["players"][0]["billing"] = "subscription"
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="API billing"):
        Config(config_file=path).load_config()
