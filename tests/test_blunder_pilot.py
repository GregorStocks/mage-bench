"""The calibration set and grading rules are independent of the live queue."""

import io
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from magebench.analysis.blunder import blunder_pilot as pilot
from magebench.analysis.blunder.blunder_eval_common import game_path_for_id, load_game
from magebench.analysis.blunder.blunder_pilot import load_pilot, score_batch
from magebench.leaderboard.leaderboard import BLUNDER_WEIGHTS


def test_frozen_pilot_has_independent_game_batches() -> None:
    assert BLUNDER_WEIGHTS.keys() == pilot.SCORED
    batches = load_pilot()
    counts: Counter[str | None] = Counter()
    assert len({b["game_id"] for b in batches}) == len(batches) == 7
    for batch in batches:
        game = load_game(game_path_for_id(batch["game_id"]))
        assert game.decisions
        plays = [game.decisions[c["decision_index"]] for c in batch["cases"]]
        assert len({d.player for d in plays}) == 1
        assert len({d.turn for d in plays}) == len(plays) == 5
        assert [d.turn for d in plays] == sorted(d.turn for d in plays)
        for d, c in zip(plays, batch["cases"], strict=True):
            assert game.llm_events[d.llm_event_indices[0]].game_seq == c["game_seq"]
            counts[c["judge"]["severity"] if c["judge"] else None] += 1
    assert counts == {None: 18, "major": 3, "moderate": 7, "minor": 4, "questionable": 3}


@pytest.fixture
def answers() -> dict:
    return {
        "pilot": "blunder-01-v1",
        "batch": 1,
        "plays": [
            {"case": 1, "verdict": "moderate", "notes": "Better line"},
            {"case": 2, "verdict": "reasonable", "notes": ""},
            {"case": 3, "verdict": "minor", "notes": "A different line"},
            {"case": 4, "verdict": "insufficient", "notes": ""},
            {"case": 5, "verdict": "questionable", "notes": ""},
        ],
        "critiques": [
            {"case": 2, "rating": "bad_line", "notes": ""},
            {"case": 3, "rating": "wrong_play", "notes": ""},
        ],
    }


def test_score_uses_the_index_threshold_and_separates_critique_quality(answers: dict) -> None:
    original = deepcopy(answers)
    result = score_batch(answers)
    assert result["calls"] == {"miss": 1, "correct_negative": 1, "hit": 1}
    assert result["excluded"] == {"insufficient": 1, "questionable": 1}
    assert result["severity_matches"] == 0
    assert result["critiques"] == {"bad_line": 1, "wrong_play": 1}
    assert result["game_id"] == "game_20260309_003722_g1"
    assert result["outcomes"][0] == {
        "case": 1,
        "decision_index": 47,
        "judge": None,
        "human": "moderate",
        "call": "miss",
    }
    assert result["outcomes"][2]["critique"] == "wrong_play"
    assert result["outcomes"][3]["call"] is None
    assert answers == original


def test_unseen_cases_do_not_count_as_negatives(answers: dict) -> None:
    answers["plays"] = [{"case": 1, "verdict": "reasonable", "notes": ""}]
    answers["critiques"] = []
    result = score_batch(answers)
    assert result["calls"] == {"correct_negative": 1}
    assert result["remaining"] == 4
    assert len(result["outcomes"]) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pilot", "unknown"),
        ("batch", 0),
        ("batch", True),
        ("plays", []),
        ("plays", [{"case": 1, "verdict": "major", "notes": " "}]),
        ("plays", [{"case": 1, "verdict": "unrecognized", "notes": ""}]),
        ("critiques", [{"case": 1, "rating": "publish", "notes": ""}]),
    ],
)
def test_reject_invalid_exports(answers: dict, field: str, value: object) -> None:
    answers[field] = value
    with pytest.raises(AssertionError):
        score_batch(answers)


def test_reject_duplicate_or_premature_answers(answers: dict) -> None:
    answers["plays"].pop()
    with pytest.raises(AssertionError, match="blind"):
        score_batch(answers)
    answers["critiques"] = []
    answers["plays"][1]["case"] = 1
    with pytest.raises(AssertionError, match="case"):
        score_batch(answers)


def test_severity_and_false_alarms(answers: dict) -> None:
    answers["plays"][2]["verdict"] = "moderate"
    answers["plays"][4]["verdict"] = "reasonable"
    result = score_batch(answers)
    assert result["calls"] == {"miss": 1, "correct_negative": 1, "hit": 1, "false_alarm": 1}
    assert result["severity_matches"] == 1
    answers["plays"][1].update(verdict="minor", notes="This line is legal")
    assert score_batch(answers)["calls"]["miss"] == 2


def test_score_from_stdin(answers: dict, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["blunder_pilot", "score"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(answers)))
    pilot.main()
    assert json.loads(capsys.readouterr().out) == score_batch(answers)


def test_verify_needs_an_actual_record_for_each_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Exercise both original judge formats and explicit, shuffled nulls using
    # one real replay. The original private judge logs are not needed in CI.
    batch = load_pilot()[0]
    game_id = batch["game_id"]
    game = load_game(game_path_for_id(game_id))
    assert game.decisions
    monkeypatch.setattr(pilot, "SAMPLES", {game_id: (5, (65, 90, 174))})
    manifest = tmp_path / "sample.json"
    manifest.write_text(json.dumps([batch]))
    monkeypatch.setattr(pilot, "MANIFEST", manifest)
    path = tmp_path / game_id / "blunder_analysis_v34_record.jsonl"
    path.parent.mkdir()
    rows = []
    for case in reversed(batch["cases"]):
        d = game.decisions[case["decision_index"]]
        prediction = case["judge"]
        if d.index == 65:
            prediction["actionTaken"] = prediction.pop("action_taken")
            prediction["betterLine"] = prediction.pop("better_line")
        rows.append(
            json.dumps(
                {
                    "decision_index": d.index,
                    "player": d.player,
                    "snapshot_index": d.snapshot_index,
                    "response": json.dumps(prediction),
                }
            )
        )
    path.write_text("\n".join(rows))
    monkeypatch.setattr(sys, "argv", ["blunder_pilot", "verify", "--logs", str(tmp_path)])
    pilot.main()
    path.write_text("\n".join(rows[:-1]))
    with pytest.raises(AssertionError, match="distinct predictions"):
        pilot.main()
    path.write_text("\n".join(rows).replace('"response": "null"', '"response": "seems reasonable"'))
    with pytest.raises(AssertionError):
        pilot.main()
