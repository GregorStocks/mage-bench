"""Reproduce the blind development sample and score clipboard responses offline."""

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from magebench.analysis.blunder.blunder_eval_common import game_path_for_id, load_game
from magebench.analysis.blunder.blunder_llm import parse_annotation
from magebench.game.game_export_types import Decision, GameExport, ToolCallEvent

PILOT = "blunder-01-v1"
SCORED = frozenset({"minor", "moderate", "major"})
MANIFEST = Path(__file__).with_name("pilot-v1.json")
# Hand-picked v34 flags cover combat, mana, timing and sequencing. Fill each
# batch with randomly ordered, explicitly judged nulls from the same seat.
# Original record count and decision indices, in batch order.
SAMPLES = {
    "game_20260309_003722_g1": (201, (65, 90, 174)),
    "game_20260319_235454": (88, (87, 106)),
    "game_20260320_102217": (234, (102, 125, 144)),
    "game_20260326_075453": (156, (60, 111, 210)),
    "game_20260326_192635_g2": (128, (78, 144)),
    "game_20260327_070751_g1": (157, (42, 48)),
    "game_20260327_070751_g2": (280, (111, 165)),
}
QUESTIONS = {
    "Play spells and abilities",
    "Play instants and activated abilities",
    "Select attackers",
    "Select blockers",
}


def load_pilot() -> list[dict]:
    batches = json.loads(MANIFEST.read_text())
    assert isinstance(batches, list) and [b["game_id"] for b in batches] == list(SAMPLES)
    for batch in batches:
        cases = batch["cases"]
        assert len(cases) == 5
        for case in cases:
            judge = case["judge"]
            assert judge is None or judge["severity"] in {*SCORED, "questionable"}
    return batches


def _prediction(response: str) -> dict | None:
    result = parse_annotation(response)
    if result is None:
        # The general parser accepts prose like "reasonable". Require an actual
        # null verdict here, including the two fenced ones in these recordings.
        assert response.strip().splitlines()[-1] == "null" or response.strip().endswith("\nnull\n```")
        return None
    # The original archive contains two distinct v34 judge instructions.
    match result:
        case {"actionTaken": action, "betterLine": line} | {"action_taken": action, "better_line": line}:
            assert len(result) == 4
            return {
                "severity": result["severity"],
                "description": result["description"],
                "action_taken": action,
                "better_line": line,
            }
        case _:
            raise AssertionError("Unexpected v34 prediction")


def _case(game: GameExport, d: Decision, judge: dict | None) -> dict | None:
    """Only use self-contained seat prompts. A spectator snapshot can lag even at the same seq."""
    if d.message not in QUESTIONS or not d.choices or d.step is None or d.is_forced or d.cast_rolled_back:
        return None
    if not d.action_result or d.action_result.get("success") is not True:
        return None
    source = game.llm_events[d.llm_event_indices[0]]
    assert isinstance(source, ToolCallEvent) and source.player == d.player
    prompt = json.loads(source.result)
    snapshot = game.snapshots[d.snapshot_index]
    if "board" not in prompt or prompt.get("stack") or snapshot.seq != source.game_seq:
        return None
    if snapshot.priority_player != d.player or snapshot.turn != d.turn or snapshot.step != d.step:
        return None
    if any(not c.name for c in d.choices):
        return None
    assert prompt["message"] == d.message and source.game_seq is not None
    return {"decision_index": d.index, "game_seq": source.game_seq, "judge": judge}


def reproduce(logs: Path) -> list[dict]:
    """Audit against the original per-decision records. Never infer a negative from an absent annotation."""
    batches = []
    for game_id, (count, anchors) in SAMPLES.items():
        game = load_game(game_path_for_id(game_id))
        assert game.decisions
        paths = list((logs / game_id).glob("blunder_analysis_v34_*.jsonl"))
        assert len(paths) == 1, f"{game_id} requires one original v34 judge log, found {len(paths)}"
        records = [json.loads(line) for line in paths[0].read_text().splitlines()]
        by_index = {r["decision_index"]: r for r in records}
        assert len(by_index) == len(records) == count, f"{game_id} requires {count} distinct predictions"
        seat = game.decisions[anchors[0]].player
        pool = {}
        for index, record in by_index.items():
            d = game.decisions[index]
            assert (index, record["player"], record["snapshot_index"]) == (d.index, d.player, d.snapshot_index)
            judge = _prediction(record["response"])
            if index in anchors:
                assert judge is not None
            if d.player == seat and (index in anchors or judge is None):
                case = _case(game, d, judge)
                if case is not None:
                    pool[index] = case

        assert set(anchors) <= pool.keys(), f"{game_id} has an ineligible anchor"
        picked = list(anchors)
        turns = {game.decisions[i].turn for i in picked}
        assert len(turns) == len(picked)
        # Stable random order, independent of log order and Python's random implementation.
        for i in sorted(pool, key=lambda i: hashlib.sha256(f"pilot-v1/{game_id}/{i}".encode()).digest()):
            if game.decisions[i].turn in turns:
                continue
            picked.append(i)
            turns.add(game.decisions[i].turn)
            if len(picked) == 5:
                break
        assert len(picked) == 5, f"Too few eligible controls for {game_id}"
        batches.append({"game_id": game_id, "cases": [pool[i] for i in sorted(picked)]})
    return batches


def score_batch(batch: dict) -> dict:
    """Count play detection, severity and critique quality separately. No writes or model calls."""
    assert batch["pilot"] == PILOT, "Wrong pilot"
    number = batch["batch"]
    manifest = load_pilot()
    assert type(number) is int and 1 <= number <= len(manifest), "Invalid batch"
    sample = manifest[number - 1]
    cases = sample["cases"]
    plays, critiques = batch["plays"], batch["critiques"]
    assert isinstance(plays, list) and 0 < len(plays) <= len(cases)
    assert isinstance(critiques, list) and (not critiques or len(plays) == len(cases)), "Finish blind judgments first"
    calls: Counter[str] = Counter()
    excluded: Counter[str] = Counter()
    quality: Counter[str] = Counter()
    outcomes = []
    matches = 0
    for i, play in enumerate(plays, 1):
        assert type(play["case"]) is int and play["case"] == i, f"Expected case {i}"
        verdict, notes = play["verdict"], play["notes"]
        assert isinstance(notes, str)
        case = cases[i - 1]
        judge = case["judge"]["severity"] if case["judge"] else None
        call = None
        if verdict in ("questionable", "insufficient"):
            excluded[verdict] += 1
        else:
            assert verdict == "reasonable" or (verdict in SCORED and notes.strip()), f"Invalid judgment on case {i}"
            if judge in SCORED:
                call = "false_alarm" if verdict == "reasonable" else "hit"
                matches += judge == verdict
            else:
                call = "correct_negative" if verdict == "reasonable" else "miss"
            calls[call] += 1
        outcomes.append(
            {"case": i, "decision_index": case["decision_index"], "judge": judge, "human": verdict, "call": call}
        )

    flagged = [i for i, c in enumerate(cases, 1) if c["judge"] is not None]
    assert len(critiques) <= len(flagged)
    for i, review in enumerate(critiques):
        assert type(review["case"]) is int and review["case"] == flagged[i], "Unexpected critique case"
        assert review["rating"] in ("publish", "wrong_play", "bad_line", "severity", "unclear")
        assert isinstance(review["notes"], str)
        quality[review["rating"]] += 1
        outcomes[review["case"] - 1]["critique"] = review["rating"]
    return {
        "batch": number,
        "game_id": sample["game_id"],
        "outcomes": outcomes,
        "remaining": len(cases) - len(plays),
        "calls": dict(calls),
        "excluded": dict(excluded),
        "severity_matches": matches,
        "critiques": dict(quality),
        "critiques_remaining": len(flagged) - len(critiques),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="Check the sample against the original v34 recordings")
    verify.add_argument("--logs", type=Path, default=Path.home() / ".mage-bench" / "logs")
    commands.add_parser("score", help="Read one clipboard export from stdin and print descriptive counts")
    args = parser.parse_args()
    if args.command == "verify":
        assert reproduce(args.logs) == load_pilot(), "Frozen pilot differs from the original judge logs"
        print(f"Verified {len(SAMPLES)} batches against {sum(n for n, _ in SAMPLES.values())} v34 predictions.")
    else:
        print(json.dumps(score_batch(json.load(sys.stdin)), indent=2))
