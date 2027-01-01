#!/usr/bin/env python3
"""Derive blunder baseline from current game file annotations.

Check for annotations attached to each reviewed decision in the current export.

No LLM calls -- reads directly from game files.

Usage:
    uv run python -m magebench.cli.analysis.blunder_baseline
"""

from datetime import UTC, datetime

from magebench.analysis.blunder.blunder_eval_common import (
    baseline_source,
    game_path_for_id,
    load_game,
    load_ground_truth,
    lookup_annotation_for_decision,
    reviewed_plays,
    save_baseline,
)


def derive_baseline() -> dict:
    """Derive baseline results from annotations with matching decision indices."""
    all_gt = load_ground_truth()
    results: dict[str, dict] = {}

    # Collect validated entries grouped by game
    games_with_validated: dict[str, list[dict]] = {}
    for game_id, entries in all_gt.items():
        validated = [e for e in entries if e.get("verdict") is not None]
        if validated:
            games_with_validated[game_id] = validated

    assert games_with_validated, "Cannot derive a baseline without reviewed decisions"

    for game_id, entries in sorted(games_with_validated.items()):
        data = load_game(game_path_for_id(game_id))
        assert data.blunder_script_version > 0, f"No recorded blunder analysis for {game_id}"
        for pk, decision in reviewed_plays(game_id, entries, data.decisions):
            match = lookup_annotation_for_decision(decision, data.annotations)
            results[pk] = {"annotation_version": data.blunder_script_version, "detected": match is not None}
            if match is not None:
                results[pk].update(severity=match.severity, description=match.description)

    return {
        "source": "game_annotations",
        "generated_at": datetime.now(UTC).isoformat(),
        "results": results,
    }


def main() -> None:
    baseline = derive_baseline()
    source = baseline_source(baseline)
    save_baseline(baseline)

    detected = sum(1 for r in baseline["results"].values() if r["detected"])
    total = len(baseline["results"])
    print(f"Baseline from {source}")
    print(f"Detected {detected} of {total} reviewed plays")
    print("Written to blunder_baseline.json")


if __name__ == "__main__":
    main()
