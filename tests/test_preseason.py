"""Preseason plans and reports must be safe to inspect without provider credentials."""

import json
from contextlib import nullcontext
from itertools import combinations, product
from types import SimpleNamespace

import pytest

from magebench.cli import preseason
from magebench.game.game_export_types import AgentActivityEvent, LlmResponseEvent, LlmUsage, require_game_export
from magebench.game.game_exports import load_raw_game_export
from magebench.orchestration.config import CliPlayer, Config


def test_schedule_resolves_every_deck_and_opener_without_launching(tmp_path):
    players = list(preseason.FIELD)
    plan = preseason.schedule(players, seed=42, rounds=1)
    assert plan == preseason.schedule(players, seed=42, rounds=1)
    assert plan["decks"] != preseason.schedule(players, seed=43, rounds=1)["decks"]
    assert plan["openrouter_estimate_usd"] == plan["openrouter_limit_usd"] == 0
    assert len(plan["games"]) == 40
    assert len(plan["decks"]) == 2
    for filename, deck in plan["decks"].items():
        assert sum(int(line.split()[0]) for line in deck.splitlines()[1:]) == 40
        (tmp_path / filename).write_text(deck)
    expected = set(combinations(plan["settings"], 2))
    seen = {}
    for index, fixture in enumerate(plan["games"], 1):
        left, right = fixture["players"]
        pair = left["name"], right["name"]
        assert {left["deck"], right["deck"]} == set(plan["decks"])
        seen.setdefault(pair, set()).add((left["deck"], fixture["startingPlayer"]))
        config = preseason._config(tmp_path, index, fixture, plan["rules"])
        config.load_config()
        request = config.game_request(preseason.ROOT, tmp_path)
        assert config.skip_post_game_prompts and not config.tournament_game
        assert request["startingPlayer"] == fixture["startingPlayer"]
        assert not request["choosingPlayer"] and not request["skipInitShuffling"]
        for seat in config.external_players:
            assert isinstance(seat, CliPlayer)
            pin = plan["settings"][seat.name]
            assert seat.route.inference.billing == pin["billing"] == "subscription"
            assert seat.objective == pin["objective"]
            assert seat.tools == pin["tools"]
            assert seat.harness.version == pin["version"]
    assert seen == {pair: set(product(plan["decks"], pair)) for pair in expected}


@pytest.mark.parametrize("players", [["codex"], ["mad", "mad"], ["pilot", "codex"]])
def test_invalid_fields(players):
    with pytest.raises(ValueError, match="distinct competitors"):
        preseason.schedule(players, 0, 1)


@pytest.mark.parametrize(
    "overrides", [{"tournamentGame": True}, {"skipPostGamePrompts": False}, {"startingPlayer": "nobody"}]
)
def test_starter_only_allowed_for_local_duel_seat(tmp_path, overrides):
    path = tmp_path / "bad.json"
    data = json.loads((preseason.ROOT / "configs/jumpstart-dumb.json").read_text())
    path.write_text(json.dumps({**data, "startingPlayer": "MAD", **overrides}))
    with pytest.raises(ValueError, match="startingPlayer"):
        Config(config_file=path).load_config()


def test_changed_plan_cannot_launch(tmp_path):
    plan = preseason.schedule(["codex", "mad"], 42, 1)
    plan["games"][0]["players"][0]["route"] = "openrouter"
    (tmp_path / "schedule.json").write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="changed"):
        preseason.run(tmp_path)
    assert not (tmp_path / "inputs").exists()


def test_stops_and_records_first_failure_without_replaying(tmp_path, monkeypatch):
    plan = preseason.schedule(["mad", "monte-carlo"], 42, 1)
    (tmp_path / "schedule.json").write_text(json.dumps(plan))
    monkeypatch.setattr(preseason, "benchmark_service", lambda *_args, **_kwargs: nullcontext(object()))
    session = SimpleNamespace(game_dir=tmp_path / "game_1", failure="seat timeout")
    monkeypatch.setattr(preseason, "run_orchestrator", lambda *_args, **_kwargs: SimpleNamespace(sessions=[session]))
    assert preseason.run(tmp_path) == 1
    result = json.loads((tmp_path / "results.json").read_text())
    assert [r["failure"] for r in result["games"]] == ["seat timeout"]
    assert result["pairings"][0]["failed"] == 1
    assert result["pairings"][0]["players"]["MAD"]["win_rate"] is None
    assert not list((tmp_path / "exhibitions").iterdir())
    with pytest.raises(FileExistsError):
        preseason.run(tmp_path)


def test_pairing_report_counts_draws_coverage_and_unpriced_seats():
    path = preseason.ROOT / "website/public/games/exhibitions/game_20261231_080407.json5.gz"
    metrics = preseason._metrics(require_game_export(load_raw_game_export(path)))
    assert metrics["PiAgent"]["responses"] == metrics["PiAgent"]["usage_receipts"] == 93
    assert metrics["Pilot"]["with_reasoning"] == 26
    assert metrics["Pilot"]["prompt_tokens"] == 724023
    row = {
        "players": list(metrics),
        "metrics": metrics,
        "reported_usd": {},
        "unpriced_players": list(metrics),
        "wall_seconds": 4,
    }
    (draw,) = preseason._pairings([dict(row, winner=None)])
    assert draw["reported_usd"] is None and draw["players"]["Pilot"]["wilson_95"] is None
    (summary,) = preseason._pairings(
        [
            dict(row, winner=None),
            dict(row, winner="Pilot", reported_usd={"Pilot": 0.0}, unpriced_players=["PiAgent"]),
        ]
    )
    assert summary["draws"] == 1 and summary["wall_seconds"] == 8
    assert summary["unpriced_seats"] == 3 and summary["reported_usd"] == 0
    assert summary["players"]["Pilot"]["win_rate"] == 1
    assert summary["players"]["Pilot"]["wilson_95"] == pytest.approx((0.20654, 1), abs=0.00001)
    assert summary["players"]["PiAgent"]["tool_calls_failed"] == 4


def test_terminal_claude_usage_belongs_to_its_seat_without_inflating_response_counts():
    players = [SimpleNamespace(name=name, tool_calls_ok=1, tool_calls_failed=0) for name in ("Claude", "Gemini")]
    events = [
        LlmResponseEvent(type="llm_response", player="Claude", reasoning_summary="Block."),
        LlmResponseEvent(type="llm_response", player="Gemini", usage=LlmUsage(prompt_tokens=8, completion_tokens=2)),
        AgentActivityEvent(type="agent_activity", player="Claude", activity="tool"),
        AgentActivityEvent(
            type="agent_activity",
            player="Claude",
            activity="tool",
            usage=LlmUsage(prompt_tokens=90, completion_tokens=7),
        ),
    ]
    metrics = preseason._metrics(SimpleNamespace(players=players, llm_events=events))
    assert metrics["Claude"] == {
        "responses": 1,
        "with_reasoning": 1,
        "tool_calls_ok": 1,
        "tool_calls_failed": 0,
        "prompt_tokens": 90,
        "completion_tokens": 7,
        "usage_receipts": 1,
    }
    assert metrics["Gemini"]["prompt_tokens"] == 8
    assert metrics["Gemini"]["usage_receipts"] == 1
