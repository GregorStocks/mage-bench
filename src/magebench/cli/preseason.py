"""Plan and run unrated, counterbalanced Jumpstart exhibitions on the local game service."""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import time
from itertools import combinations
from pathlib import Path

from magebench.game.export_game import build_export
from magebench.game.game_export_types import AgentActivityEvent, GameExport, LlmResponseEvent, require_game_export
from magebench.game.game_exports import write_raw_game_export
from magebench.game.harness_epoch import HARNESS_EPOCH
from magebench.game.jumpstart import generate_dck, load_jumpstart_themes
from magebench.game.presets import cpu_harness
from magebench.orchestration.config import CliPlayer, Config
from magebench.orchestration.orchestrator import benchmark_service, run_orchestrator

ROOT = Path(__file__).resolve().parents[3]
NATIVE = ("codex", "claude", "antigravity")
FIELD = (*NATIVE, "mad", "monte-carlo")


def _read(path: Path) -> dict:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object in {path}")
    return data


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _field(players: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """Use the same model, effort, version and billing route as the standalone configurations."""
    if len(players) < 2 or len(players) != len(set(players)) or not set(players) <= set(FIELD):
        raise ValueError(f"Choose at least two distinct competitors from {FIELD}")
    cpus = _read(ROOT / "configs/jumpstart-dumb.json")["players"]
    seats = []
    settings: dict[str, dict] = {}
    for name in players:
        if name in NATIVE:
            path = ROOT / f"configs/jumpstart-{name}.json"
            config = Config(config_file=path)
            config.load_config()
            (player,) = config.external_players
            seat = _read(path)["players"][0]
            if (
                not isinstance(player, CliPlayer)
                or player.route.inference.billing != "subscription"
                or seat["type"] != name
            ):
                raise ValueError(f"{name} requires a subscription route")
            harness = player.harness
            settings[player.name] = {
                "objective": player.objective,
                "tools": player.tools,
                "decision_timeout_seconds": player.decision_timeout_seconds,
                "billing": player.route.inference.billing,
            }
        else:
            (seat,) = [p for p in cpus if p["ai"] == "COMPUTER_" + name.upper().replace("-", "_")]
            harness = cpu_harness(seat["ai"], ROOT)
            settings[seat["name"]] = {}
        settings[seat["name"]].update(harness=harness.name, version=harness.version)
        seats.append(seat)
    return seats, settings


def schedule(players: list[str], seed: int, rounds: int) -> dict:
    """Every pairing plays both sides of the same two decks and opens once with each."""
    if type(rounds) is not int or rounds < 1 or type(seed) is not int:
        raise ValueError("Expected an integer seed and a positive number of rounds")
    seats, settings = _field(players)
    rng = random.Random(seed)
    themes = load_jumpstart_themes(ROOT)
    games: list[dict] = []
    decks = {}
    for number in range(1, rounds + 1):
        a, b, c, d = rng.sample(themes, 4)
        paths = []
        for first, second in [(a, b), (c, d)]:
            filename = f"{first.theme}+{second.theme}.dck"
            decks[filename] = generate_dck(first, second)
            paths.append(filename)
        for left, right in combinations(seats, 2):
            for i in (0, 1):
                games.extend(
                    {
                        "round": number,
                        "startingPlayer": starter["name"],
                        "players": [dict(left, deck=paths[i]), dict(right, deck=paths[1 - i])],
                    }
                    for starter in (left, right)
                )
    return {
        "players": players,
        "seed": seed,
        "rounds": rounds,
        "settings": settings,
        "epoch": HARNESS_EPOCH,
        "openrouter_estimate_usd": 0,
        "openrouter_limit_usd": 0,
        "rules": {
            "skipPostGamePrompts": True,
            "gameType": "Two Player Duel",
            "deckType": "Limited",
            "matchTimeLimit": "MIN__60",
            "matchBufferTime": "NONE",
            "customStartLife": 0,
        },
        "decks": decks,
        "games": games,
    }


def _config(directory: Path, index: int, fixture: dict, rules: dict) -> Config:
    path = directory / f"fixture-{index}.json"
    _write(
        path,
        {
            **rules,
            "startingPlayer": fixture["startingPlayer"],
            "players": [dict(p, deck=str(directory / p["deck"])) for p in fixture["players"]],
        },
    )
    return Config(config_file=path, series_game_number=index, log_dir=directory.parent / "logs")


def _replay(directory: Path, logs: Path, fixture: dict) -> GameExport:
    game = build_export(logs)
    first = next((s.active_player for s in game.snapshots if s.turn == 1 and s.active_player), None)
    if first != fixture["startingPlayer"]:
        raise ValueError(f"{game.id}: expected {fixture['startingPlayer']} to play first, saw {first}")
    decks = {p["name"]: Path(p["deck"]).stem.replace("-", " ") for p in fixture["players"]}
    if {p.name: p.deck_name for p in game.players} != decks:
        raise ValueError(f"{game.id}: replay decks differ from the scheduled decks")
    if game.tournament is not None or game.deck_type != "Limited":
        raise ValueError(f"{game.id}: expected a Jumpstart exhibition")
    replay = require_game_export(dict(game.to_dict(), annotations=[], blunder_script_version=0), source=game.id)
    write_raw_game_export(directory / f"{game.id}.json5", replay)
    return replay


def _metrics(game: GameExport) -> dict:
    seats = {}
    for player in game.players:
        events = [
            e
            for e in game.llm_events
            if isinstance(e, (LlmResponseEvent, AgentActivityEvent)) and e.player == player.name
        ]
        responses = [e for e in events if isinstance(e, LlmResponseEvent)]
        # Claude Code reports the whole conversation on the final tool result.
        usage = [e.usage for e in events if e.usage is not None]
        seats[player.name] = {
            "tool_calls_ok": player.tool_calls_ok,
            "tool_calls_failed": player.tool_calls_failed,
            "responses": len(responses),
            "with_reasoning": sum(bool(r.reasoning_summary or r.thinking) for r in responses),
            "prompt_tokens": sum(u.prompt_tokens for u in usage if u.prompt_tokens is not None),
            "completion_tokens": sum(u.completion_tokens for u in usage if u.completion_tokens is not None),
            "usage_receipts": len(usage),
        }
    return seats


def _wilson(wins: int, n: int) -> tuple[float, float] | None:
    """Descriptive 95% Wilson bounds on the fraction of decisive games won."""
    if not n:
        return None
    z = 1.96
    center = wins + z**2 / 2
    margin = z * math.sqrt(wins * (n - wins) / n + z**2 / 4)
    return (center - margin) / (n + z**2), (center + margin) / (n + z**2)


def _pairings(results: list[dict]) -> list[dict]:
    groups: dict[tuple[str, ...], list[dict]] = {}
    for result in results:
        groups.setdefault(tuple(result["players"]), []).append(result)
    summaries = []
    for names, rows in groups.items():
        scored = [row for row in rows if "winner" in row]
        decided = [row for row in scored if row["winner"] is not None]
        totals = {}
        for name in names:
            wins = sum(row["winner"] == name for row in decided)
            totals[name] = {
                "wins": wins,
                "wilson_95": _wilson(wins, len(decided)),
                "win_rate": wins / len(decided) if decided else None,
                **{
                    key: sum(row["metrics"][name][key] for row in scored)
                    for key in (
                        "tool_calls_ok",
                        "tool_calls_failed",
                        "responses",
                        "with_reasoning",
                        "prompt_tokens",
                        "completion_tokens",
                        "usage_receipts",
                    )
                },
            }
        billed = [row for row in rows if "reported_usd" in row]
        receipts = [cost for row in billed for cost in row["reported_usd"].values()]
        summaries.append(
            {
                "players": totals,
                "games": len(rows),
                "failed": len(rows) - len(scored),
                "draws": len(scored) - len(decided),
                "wall_seconds": sum(row["wall_seconds"] for row in rows),
                "reported_usd": sum(receipts) if receipts else None,
                "unpriced_seats": sum(len(row["unpriced_players"]) for row in billed),
            }
        )
    return summaries


def run(directory: Path) -> int:
    """Recreate inputs before launching, and record each result before starting the next game."""
    saved = _read(directory / "schedule.json")
    plan = schedule(saved["players"], saved["seed"], saved["rounds"])
    if saved != plan:
        raise ValueError("Schedule or pinned inputs changed. Create a new plan.")
    inputs = directory / "inputs"
    inputs.mkdir()
    exhibitions = directory / "exhibitions"
    exhibitions.mkdir()
    for filename, deck in plan["decks"].items():
        (inputs / filename).write_text(deck)
    configs = [_config(inputs, i, g, plan["rules"]) for i, g in enumerate(plan["games"], 1)]
    results = []
    agents = min(2, len(set(plan["players"]) & set(NATIVE)))
    with benchmark_service(ROOT, configs[0], tables=1, agents_per_table=agents) as service:
        for i, (config, fixture) in enumerate(zip(configs, plan["games"], strict=True), 1):
            start = time.monotonic()
            batch = run_orchestrator(config, ROOT, service=service)
            (session,) = batch.sessions
            row = {
                "fixture": i,
                "players": [p["name"] for p in fixture["players"]],
                "id": session.game_dir.name,
                "wall_seconds": round(time.monotonic() - start, 3),
            }
            if session.failure is not None:
                row["failure"] = session.failure
            else:
                costs = batch.game_costs[0]
                row.update(reported_usd=costs.reported_usd, unpriced_players=costs.unpriced_players)
                try:
                    game = _replay(exhibitions, session.game_dir, fixture)
                except (OSError, ValueError, RuntimeError, AssertionError, KeyError) as exc:
                    row["failure"] = f"Replay verification failed: {exc}"
                else:
                    row.update(winner=game.winner, metrics=_metrics(game))
            results.append(row)
            _write(directory / "results.json", {"games": results, "pairings": _pairings(results)})
            if "failure" in row:
                print(f"{i}/{len(configs)} {row['id']}: {row['failure']}", flush=True)
                return 1
            print(f"{i}/{len(configs)} {row['id']}: {row['winner']}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    plan = commands.add_parser("plan", help="Save a schedule without launching any players")
    plan.add_argument("name")
    plan.add_argument("--players", nargs="+", choices=FIELD, required=True)
    plan.add_argument("--seed", type=int, required=True)
    plan.add_argument("--rounds", type=int, default=1)
    commands.add_parser("run", help="Play a saved schedule using subscription allowances or CPUs").add_argument("name")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("Use letters, digits, hyphens and underscores for the schedule name")
    directory = Path.home() / ".mage-bench/preseason" / args.name
    if args.command == "plan":
        data = schedule(args.players, args.seed, args.rounds)
        directory.mkdir(mode=0o700, parents=True)
        _write(directory / "schedule.json", data)
        print(f"{len(data['games'])} games, $0 OpenRouter limit. Subscription seats consume allowance. {directory}")
        return 0
    return run(directory)


if __name__ == "__main__":
    raise SystemExit(main())
