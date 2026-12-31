"""End-to-end standings checks with isolated copies of mixed game seats."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from magebench.cli import tournament_game
from magebench.cli.conclude_season import eligible_entrants
from magebench.game.competitors import competitor_key
from magebench.game.game_export_types import game_export_to_jsonable
from magebench.game.game_exports import load_raw_game_export
from magebench.game.presets import load_presets, load_toolsets
from magebench.leaderboard.matchmaker import (
    _build_matchup_matrix,
    _load_rated_games,
    _pool,
    get_round_robin_matchup,
    pick_round_robin_format,
)
from magebench.leaderboard.registry import (
    historical_key,
    load_competitors,
    load_inactive_statuses,
    preset_index,
)
from magebench.leaderboard.website_data import generate_all_website_data

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "puppeteer/presets.json"
EXHIBITION = ROOT / "website/public/games/exhibitions/game_20261231_080407.json5.gz"
PILOT, PI, MAD, MONTE_CARLO = "gpt54n-low", "gpt54n-low-pi", "xmage-mad", "xmage-monte-carlo"


@pytest.fixture
def archive(tmp_path):
    games = tmp_path / "games"
    games.mkdir()
    (games / "exhibitions").mkdir()
    (tmp_path / "season.json").write_text(json.dumps({"current_season": 3}))
    return games


def _duel():
    duel = load_raw_game_export(EXHIBITION)
    duel.update(season=3, llm_events=[], actions=[], snapshots=[], annotations=[], decisions=[])
    pilot, pi = duel["players"]
    pilot.update(name="Alice van A", total_cost_usd=1.5, placement=2)
    pi.update(name="Mirror #2", total_cost_usd=0.25, placement=1)
    duel["winner"] = pi["name"]
    return duel


def _registered_duel():
    # The exhibition remains pinned when current presets change prompts, tools or versions.
    duel = _duel()
    roster = load_competitors(PRESETS)
    preset = load_presets(PRESETS)["presets"][PILOT]
    tools = load_toolsets(PRESETS)[preset["toolset"]]
    for player, name in zip(duel["players"], [PILOT, PI], strict=True):
        seat = roster[name]
        player.update(
            model=seat.model,
            reasoning_effort=seat.effort,
            tools=tools,
            harness=game_export_to_jsonable(seat.harness),
            competitor_key=seat.key,
        )
    return duel


def _write(games, index, duel):
    game_id = f"game_20270101_{index:06}"
    (games / f"{game_id}.json5").write_text(json.dumps({**duel, "id": game_id, "timestamp": game_id[5:]}))
    return game_id


def _cpu(name):
    seat = load_competitors(PRESETS)[name]
    return {
        "name": name,
        "type": "cpu",
        "competitor_key": seat.key,
        "harness": {"name": seat.harness.name, "version": seat.harness.version},
        "tool_calls_ok": 0,
        "tool_calls_failed": 0,
        "thinking_time_secs": 0,
    }


def _build(games):
    data = games.parent / "data"
    generate_all_website_data(games, data, PRESETS.with_name("models.json"), games.parent / "season.json")
    return {file.stem: json.loads(file.read_text()) for file in data.glob("*.json")}


def test_same_model_cross_harness_billing_and_unrated_games(archive):
    duel = _duel()
    pilot, pi = duel["players"]
    a, b = (p["competitor_key"] for p in duel["players"])
    duel["llm_events"] = [
        {"type": "llm_response", "player": pi["name"], "latency_ms": 1250, "usage": {"prompt_tokens": 123}}
    ]
    first = _write(archive, 1, duel)
    pi["inference"] = {"provider": "openai", "billing": "subscription"}
    del pi["total_cost_usd"]
    _write(archive, 2, duel)
    _write(archive / "exhibitions", 3, duel)
    _write(archive, 4, dict(duel, tournament="season-3"))
    _write(archive, 5, dict(duel, winner=None))
    reports = _build(archive)

    for report in ["benchmark-results", "benchmark-results-season-3"]:
        board = reports[report]
        assert board["formats"]["jumpstart"]["totalGames"] == board["formats"]["combined"]["totalGames"] == 2
        winner, loser = board["models"]
        assert winner["competitorKey"] == b and loser["competitorKey"] == a
        assert winner["rating"] == 1631 and loser["rating"] == 1569
        assert winner["modelId"] == loser["modelId"] == pilot["model"]
        assert "Pi 1.12.0" in winner["modelName"] and "Pilot 1" in loser["modelName"]
        assert (winner["apiCostSamples"], winner["avgApiCost"], winner["subscriptionGames"]) == (1, 0.25, 1)

    assert len(reports["ratings"]) == 2
    assert reports["ratings"][first] == {a: {"before": 1600, "after": 1584}, b: {"before": 1600, "after": 1616}}
    # Operational metrics include tournament and incomplete games. The exhibition stays separate.
    models = reports["model-stats"]["models"]
    assert set(models) == {a, b}
    epoch = str(duel["harness_epoch"])
    bucket = models[b]["epochs"][epoch]
    assert bucket["totalPromptTokens"] == 492
    assert (bucket["latencySamples"], bucket["latencyP50"]) == (4, 1.2)
    assert reports["internals-data"]["games"][0]["players"][1]["latencyP50"] == 1.2
    assert (bucket["apiCostSamples"], bucket["totalCostUsd"], bucket["subscriptionGames"]) == (1, 0.25, 3)
    assert reports["internals-data"]["games"][1]["players"][1]["costUsd"] is None


def test_two_seats_with_the_same_key_get_one_neutral_rating(archive):
    duel = _registered_duel()
    pilot = duel["players"][0]
    mirror = dict(pilot, name="Another Alice", placement=1)
    game_id = _write(archive, 1, dict(duel, players=[pilot, mirror], winner=mirror["name"]))
    reports = _build(archive)
    [row] = reports["benchmark-results"]["models"]
    assert (row["rating"], row["gamesPlayed"], row["winRate"]) == (1600, 2, 0.5)
    assert reports["ratings"][game_id] == {pilot["competitor_key"]: {"before": 1600, "after": 1600}}
    assert (
        pick_round_robin_format(
            ["Limited", "Constructed - Modern"], [PILOT, PILOT], archive, season_path=archive.parent / "season.json"
        )
        == "Constructed - Modern"
    )


def test_cpu_baselines_have_real_ratings_and_no_inference_stats(archive):
    duel = _duel()
    mad, monte = _cpu(MAD), _cpu(MONTE_CARLO)
    pi = duel["players"][1]
    _write(archive, 1, dict(duel, players=[mad, monte], winner=MAD))
    _write(archive, 2, dict(duel, players=[pi, monte], winner=pi["name"]))
    reports = _build(archive)
    rated = {m["competitorKey"]: m for m in reports["benchmark-results"]["models"]}
    assert len(rated) == 3
    assert rated[mad["competitor_key"]]["rating"] == 1616
    assert rated[monte["competitor_key"]]["rating"] == 1569
    assert "MAD" in rated[mad["competitor_key"]]["modelName"]
    assert "Monte Carlo" in rated[monte["competitor_key"]]["modelName"]
    for cpu in (mad, monte):
        row = rated[cpu["competitor_key"]]
        assert row["modelId"] is None and row["avgApiCost"] is None and "AI" in row["modelName"]
    assert list(reports["model-stats"]["models"]) == [pi["competitor_key"]]
    assert [len(g["players"]) for g in reports["internals-data"]["games"]] == [0, 1]


def test_matchmaker_counts_exact_seats_and_excludes_tournament_and_unrated(archive):
    duel = _registered_duel()
    _write(archive, 1, duel)
    _write(archive / "exhibitions", 2, duel)
    _write(archive, 3, dict(duel, tournament="season-3"))
    _write(archive, 4, dict(duel, winner=None))
    _write(archive, 5, dict(duel, season=2))
    _write(archive, 6, dict(duel, players=[_cpu(MAD), _cpu(MONTE_CARLO)], winner=MAD))
    season = archive.parent / "season.json"
    pool = [PILOT, PI, MAD, MONTE_CARLO]
    active, _ = _pool(PRESETS, None)
    assert PILOT in active and not set(active).intersection(pool[1:])
    _, index = _pool(PRESETS, pool)
    pairs, counts = _build_matchup_matrix(_load_rated_games(archive, season), index)
    assert pairs == {(PILOT, PI): 1, (MAD, MONTE_CARLO): 1}
    assert counts == dict.fromkeys(pool, 1)
    for names in ([PILOT, PI], [MAD, MONTE_CARLO]):
        picks = get_round_robin_matchup("Limited", 2, archive, season_path=season, pool=names)
        assert sorted(picks) == names
        assert (
            pick_round_robin_format(["Limited", "Constructed - Modern"], picks, archive, season_path=season)
            == "Constructed - Modern"
        )


def test_registry_and_tournament_use_the_qualified_pilot_only(archive, monkeypatch):
    duel = _registered_duel()
    _write(archive, 1, duel)
    _write(archive, 2, dict(duel, players=[_cpu(MAD), _cpu(MONTE_CARLO)], winner=MAD))
    rows = _build(archive)["benchmark-results"]["models"]
    roster = load_competitors(PRESETS)
    pilot = roster[PILOT]
    assert pilot.model
    historical = {"modelId": pilot.model, "reasoningEffort": pilot.effort}
    assert eligible_entrants([historical], roster) == [(historical, PILOT)]
    [(row, name)] = eligible_entrants([historical, *rows], roster)
    assert row["competitorKey"] == pilot.key and name == PILOT

    # A new prompt or tool choice must not silently inherit a tournament slot.
    harness = replace(pilot.harness, version="other")
    changed = replace(pilot, harness=harness, key=competitor_key(harness, pilot.model, pilot.effort, None))
    assert eligible_entrants(rows, {PILOT: changed}) == []
    assert historical_key(pilot.model, pilot.effort) not in preset_index({PILOT: pilot, "v2": changed})
    with pytest.raises(ValueError, match="same competitor"):
        preset_index({PILOT: pilot, "duplicate": pilot})
    monkeypatch.setattr(
        tournament_game,
        "load_season",
        lambda _allowed: {"current_season": 3, "tournament": str(archive / "bracket.json")},
    )
    entrant = {"seed": 1, "preset": PILOT, "competitor_key": changed.key}
    (archive / "bracket.json").write_text(json.dumps({"entrants": [entrant]}))
    with pytest.raises(AssertionError, match="qualified pilot"):
        tournament_game.load_tournament()


def test_retiring_a_pilot_cannot_retire_pi(archive):
    data = json.loads(PRESETS.read_text())
    data["presets"][PILOT]["status"] = "retired"
    file = archive / "presets.json"
    file.write_text(json.dumps(data))
    statuses = load_inactive_statuses(file)
    roster = load_competitors(file)
    assert statuses[roster[PILOT].key] == "retired"
    assert roster[PI].key not in statuses
