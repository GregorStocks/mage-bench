"""Exercise blunder evaluation with an offline judge and temporary output files."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from openai import OpenAIError

from magebench.analysis.blunder import blunder_analysis, blunder_baseline, blunder_eval, blunder_eval_common
from magebench.game.game_export_types import Annotation

GAME_ID = "game_20260214_005111_g1"
PLAY = f"{GAME_ID}:0"


@pytest.fixture
def judge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MagicMock:
    monkeypatch.setattr(blunder_eval, "TMP_DIR", tmp_path)
    monkeypatch.setattr(blunder_eval, "BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.setattr(blunder_eval_common, "BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.setattr(
        blunder_eval,
        "load_ground_truth",
        lambda: {GAME_ID: [{"decision_index": 0, "verdict": "blunder"}]},
    )
    prices = {blunder_eval.OPUS_MODEL: (5.0, 25.0)}
    monkeypatch.setattr(blunder_eval, "init_api", lambda: (MagicMock(), prices))
    monkeypatch.setattr(blunder_analysis, "get_oracle_texts", lambda _names: {})
    call = MagicMock()
    monkeypatch.setattr(blunder_analysis, "call_llm", call)
    monkeypatch.setattr("sys.argv", ["blunder_eval.py"])
    return call


def test_request_error_cannot_be_promoted(judge: MagicMock, tmp_path: Path) -> None:
    failure = OpenAIError("temporary upstream failure")
    judge.side_effect = failure
    with pytest.raises(blunder_analysis.BlunderAnalysisError, match=PLAY) as exc:
        blunder_eval.main()
    assert exc.value.__cause__ is failure
    assert not list(tmp_path.glob("blunder_eval_*.json"))


@pytest.mark.parametrize(
    "reply",
    [
        "unparseable",
        '{"severity":"minor"}',
        '{"severity":"minor","description":"test","action_taken":"pass","better_line":null}',
    ],
)
def test_exhausted_retries_cannot_be_promoted(judge: MagicMock, tmp_path: Path, reply: str) -> None:
    judge.return_value = (reply, 100, 10, 0)
    with pytest.raises(blunder_analysis.BlunderAnalysisError, match=PLAY):
        blunder_eval.main()
    assert judge.call_count == 3
    assert not list(tmp_path.glob("blunder_eval_*.json"))


def test_valid_empty_response_is_negative(judge: MagicMock, tmp_path: Path) -> None:
    judge.return_value = ("null", 100, 10, 0)
    blunder_eval.main()
    judge.assert_called_once()
    [result] = tmp_path.glob("blunder_eval_*.json")
    saved = json.loads(result.read_text())
    assert saved["results"] == {PLAY: {"detected": False}}


def test_retry_can_recover_with_valid_annotation(judge: MagicMock, tmp_path: Path) -> None:
    reply = '{"severity":"minor","description":"miss","action_taken":"pass","better_line":"attack"}'
    judge.side_effect = [('{"severity":"minor"}', 100, 10, 0), (reply, 100, 10, 0)]
    blunder_eval.main()
    assert judge.call_count == 2
    [result] = tmp_path.glob("blunder_eval_*.json")
    saved = json.loads(result.read_text())
    assert saved["results"] == {PLAY: {"detected": True, "severity": "minor", "description": "miss"}}
    assert saved["cost_usd"] == pytest.approx(0.0015)


def test_missing_play_fails_before_api_setup(judge: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    init_api = MagicMock(return_value=(MagicMock(), {}))
    monkeypatch.setattr(blunder_eval, "init_api", init_api)
    monkeypatch.setattr(blunder_eval, "load_game_context", lambda _: {"decisions": []})
    with pytest.raises(AssertionError, match=PLAY):
        blunder_eval.main()
    init_api.assert_not_called()
    judge.assert_not_called()
    assert not list(tmp_path.glob("blunder_eval_*.json"))


def test_failed_batch_leaves_no_partial_result(
    judge: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(blunder_eval, "MAX_WORKERS", 1)
    entries = [{"decision_index": 0, "verdict": "blunder"}, {"decision_index": 1, "verdict": "not_blunder"}]
    monkeypatch.setattr(blunder_eval, "load_ground_truth", lambda: {GAME_ID: entries})
    judge.side_effect = [("null", 100, 10, 0), OpenAIError("failed second play")]
    with pytest.raises(blunder_analysis.BlunderAnalysisError, match=f"{GAME_ID}:1"):
        blunder_eval.main()
    assert judge.call_count == 2
    assert not list(tmp_path.glob("blunder_eval_*.json"))


@pytest.mark.parametrize(
    ("index", "verdict", "reason"),
    [(False, "blunder", "Invalid decision index"), (0, "blunder", "Duplicate"), (1, "unknown", "Invalid verdict")],
)
def test_invalid_batch_does_not_start_judge(
    judge: MagicMock, monkeypatch: pytest.MonkeyPatch, index: object, verdict: str, reason: str
) -> None:
    entries = [{"decision_index": 0, "verdict": "blunder"}, {"decision_index": index, "verdict": verdict}]
    monkeypatch.setattr(blunder_eval, "load_ground_truth", lambda: {GAME_ID: entries})
    with pytest.raises(AssertionError, match=reason):
        blunder_eval.main()
    judge.assert_not_called()


def test_main_propagates_non_openai_error(judge: MagicMock, tmp_path: Path) -> None:
    judge.side_effect = AssertionError("unexpected bug")
    with pytest.raises(AssertionError, match="unexpected bug"):
        blunder_eval.main()
    assert not list(tmp_path.glob("blunder_eval_*.json"))


@pytest.mark.parametrize("index", [-1, 999_999])
def test_missing_play_preserves_saved_baseline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, index: int) -> None:
    path = tmp_path / "baseline.json"
    path.write_text("original")
    monkeypatch.setattr(blunder_eval_common, "BASELINE_PATH", path)
    monkeypatch.setattr(
        blunder_baseline,
        "load_ground_truth",
        lambda: {GAME_ID: [{"decision_index": index, "verdict": "blunder"}]},
    )
    with pytest.raises(AssertionError, match=f"{GAME_ID}:{index}"):
        blunder_baseline.main()
    assert path.read_text() == "original"


def test_empty_ground_truth_preserves_saved_baseline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text("original")
    monkeypatch.setattr(blunder_eval_common, "BASELINE_PATH", path)
    monkeypatch.setattr(blunder_baseline, "load_ground_truth", lambda: {GAME_ID: [{"decision_index": 0}]})
    with pytest.raises(AssertionError, match="without reviewed decisions"):
        blunder_baseline.main()
    assert path.read_text() == "original"


def test_baseline_distinguishes_a_missing_annotation_from_a_missing_play(monkeypatch: pytest.MonkeyPatch) -> None:
    game = blunder_eval_common.load_game(blunder_eval_common.game_path_for_id(GAME_ID))
    assert game.decisions
    load = MagicMock(return_value=replace(game, annotations=[]))
    monkeypatch.setattr(blunder_baseline, "load_game", load)
    monkeypatch.setattr(
        blunder_baseline, "load_ground_truth", lambda: {GAME_ID: [{"decision_index": 0, "verdict": "blunder"}]}
    )
    assert blunder_baseline.derive_baseline()["results"] == {
        PLAY: {"annotation_version": game.blunder_script_version, "detected": False}
    }
    load.assert_called_once()

    load.return_value = replace(game, decisions=[replace(game.decisions[0], index=1)])
    with pytest.raises(AssertionError, match=f"Expected {PLAY}, found decision 1"):
        blunder_baseline.derive_baseline()


def test_archive_versions_survive_baseline_round_trip_and_comparison(
    judge: MagicMock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    game = blunder_eval_common.load_game(blunder_eval_common.game_path_for_id(GAME_ID))
    assert game.decisions
    other_id = "game_20260215_110000"
    annotation = Annotation(
        type="blunder",
        decision_index=0,
        player=game.decisions[0].player,
        severity="minor",
        description="Missed an attack",
        action_taken="Pass",
        better_line="Attack",
    )
    games = {
        GAME_ID: replace(game, blunder_script_version=32, annotations=[annotation]),
        other_id: replace(game, id=other_id, blunder_script_version=11, annotations=[]),
    }
    monkeypatch.setattr(blunder_baseline, "game_path_for_id", lambda gid: Path(gid + ".json5"))
    monkeypatch.setattr(blunder_baseline, "load_game", lambda path: games[path.stem])
    monkeypatch.setattr(
        blunder_baseline,
        "load_ground_truth",
        lambda: {
            GAME_ID: [{"decision_index": 0, "verdict": "blunder"}, {"decision_index": 1, "verdict": "not_blunder"}],
            other_id: [{"decision_index": 0, "verdict": "questionable"}],
        },
    )
    blunder_baseline.main()
    baseline = blunder_eval_common.load_baseline()
    assert "blunder_script_version" not in baseline
    assert baseline["source"] == "game_annotations"
    assert baseline["results"] == {
        PLAY: {"detected": True, "severity": "minor", "description": "Missed an attack", "annotation_version": 32},
        f"{GAME_ID}:1": {"detected": False, "annotation_version": 32},
        f"{other_id}:0": {"detected": False, "annotation_version": 11},
    }
    source = "archived game annotations (1 at v11, 2 at v32)"
    assert source in capsys.readouterr().out
    judge.return_value = ("null", 100, 10, 0)
    blunder_eval.main()
    report = capsys.readouterr().out
    assert source in report
    assert "Baseline coverage: 1 of 1" in report
    assert "FN: +1 (0 -> 1)" in report


def test_comparison_identifies_a_single_judge_run(judge: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    blunder_eval_common.save_baseline({"blunder_script_version": 33, "results": {PLAY: {"detected": False}}})
    judge.return_value = ("null", 100, 10, 0)
    blunder_eval.main()
    report = capsys.readouterr().out
    assert "judge run v33" in report
    assert "archived game annotations" not in report


def test_unanalyzed_game_cannot_supply_a_baseline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    game = blunder_eval_common.load_game(blunder_eval_common.game_path_for_id(GAME_ID))
    baseline = tmp_path / "baseline.json"
    baseline.write_text("original")
    monkeypatch.setattr(blunder_eval_common, "BASELINE_PATH", baseline)
    monkeypatch.setattr(
        blunder_baseline, "load_game", lambda _: replace(game, blunder_script_version=0, annotations=[])
    )
    monkeypatch.setattr(
        blunder_baseline, "load_ground_truth", lambda: {GAME_ID: [{"decision_index": 0, "verdict": "blunder"}]}
    )
    with pytest.raises(AssertionError, match=f"No recorded blunder analysis for {GAME_ID}"):
        blunder_baseline.main()
    assert baseline.read_text() == "original"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"results": {}}, "Unknown baseline source"),
        ({"blunder_script_version": 33, "source": "game_annotations"}, "cannot also be an archive"),
        ({"blunder_script_version": True}, "Invalid judge version"),
        (
            {"source": "game_annotations", "results": {PLAY: {"annotation_version": 0}}},
            f"Invalid annotation version for {PLAY}",
        ),
    ],
)
def test_baseline_cannot_claim_an_unverified_version(data: dict, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        blunder_eval_common.baseline_source(data)
