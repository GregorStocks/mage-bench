"""Tests for the blunder evaluation harness."""

import gzip
import json
from pathlib import Path

import pytest

import magebench.analysis.blunder.blunder_eval_common as blunder_eval_common
from magebench.analysis.blunder.blunder_eval import compare_results, print_report
from magebench.analysis.blunder.blunder_eval_common import (
    compute_aftermath_index,
    decision_index,
    game_path_for_id,
    load_game,
    load_game_ground_truth,
    lookup_annotation_for_decision,
    make_seed_entry,
    merge_into_ground_truth,
    play_key,
    reverse_map_annotations,
    save_game_ground_truth,
)
from magebench.game.game_export_types import Annotation, Snapshot, ToolCallEvent

VALID_GAME_ID = "game_20260214_005111_g1"


def _write_export(path: Path) -> None:
    data = {
        "version": 9,
        "id": "game_test_001",
        "timestamp": "2026-01-01T00:00:00Z",
        "game_type": "Two Player Duel",
        "deck_type": "Constructed",
        "total_turns": 0,
        "winner": None,
        "harness_epoch": 46,
        "youtube_url": "",
        "players": [],
        "card_images": {},
        "snapshots": [],
        "actions": [],
        "llm_events": [],
        "game_over": None,
        "annotations": [],
        "blunder_script_version": 1,
        "season": 1,
        "tournament": None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name.endswith(".json5.gz"):
        with gzip.open(path, "wt") as f:
            json.dump(data, f)
        return
    path.write_text(json.dumps(data))


# --- play_key ---


class TestPlayKey:
    def test_format(self) -> None:
        assert play_key("game_test_001", 42) == "game_test_001:42"

    def test_zero_index(self) -> None:
        assert play_key("game_test_001", 0) == "game_test_001:0"


class TestGameIdValidation:
    def test_game_path_for_id_rejects_invalid_game_id(self) -> None:
        with pytest.raises(AssertionError, match="Invalid game_id"):
            game_path_for_id("../etc/passwd")

    def test_game_path_for_id_prefers_gz_export(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        games_dir = tmp_path / "website" / "public" / "games"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        gz_path = games_dir / "game_20260320_123456.json5.gz"
        json5_path = games_dir / "game_20260320_123456.json5"
        _write_export(gz_path)
        _write_export(json5_path)

        resolved = game_path_for_id("game_20260320_123456")

        assert resolved == gz_path

    def test_game_path_for_id_falls_back_to_json5(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        games_dir = tmp_path / "website" / "public" / "games"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        json5_path = games_dir / "game_20260320_123456_g1.json5"
        _write_export(json5_path)

        resolved = game_path_for_id("game_20260320_123456_g1")

        assert resolved == json5_path


class TestLoadGameValidation:
    def test_loads_export_from_games_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        games_dir = tmp_path / "website" / "public" / "games"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(tmp_path / "system-temp"),
        )
        export_path = games_dir / "game_test_001.json5.gz"
        _write_export(export_path)

        loaded = blunder_eval_common.load_game(export_path)

        assert loaded.id == "game_test_001"

    def test_loads_relative_repo_export_path(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        repo_root = tmp_path / "repo"
        games_dir = repo_root / "website" / "public" / "games"
        repo_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(tmp_path / "system-temp"),
        )
        monkeypatch.chdir(repo_root)
        export_path = games_dir / "game_test_001.json5"
        _write_export(export_path)

        loaded = blunder_eval_common.load_game(Path("website/public/games/game_test_001.json5"))

        assert loaded.id == "game_test_001"

    def test_loads_export_from_system_temp(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        temp_root = tmp_path / "system-temp"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", tmp_path / "repo-games")
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(temp_root),
        )
        export_path = temp_root / "pytest-of-gregor" / "game_test.json5.gz"
        _write_export(export_path)

        loaded = blunder_eval_common.load_game(export_path)

        assert loaded.id == "game_test_001"

    def test_rejects_path_outside_allowed_roots(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", tmp_path / "repo-games")
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(tmp_path / "system-temp"),
        )
        export_path = tmp_path / "outside" / "game_test_001.json5"
        _write_export(export_path)

        with pytest.raises(AssertionError, match="must live under one of"):
            blunder_eval_common.load_game(export_path)

    def test_rejects_unexpected_suffix_inside_allowed_root(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        games_dir = tmp_path / "website" / "public" / "games"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(tmp_path / "system-temp"),
        )
        export_path = games_dir / "game_test_001.txt"
        _write_export(export_path)

        with pytest.raises(
            AssertionError,
            match=r"filename must match game_\*\.json5 or game_\*\.json5\.gz",
        ):
            blunder_eval_common.load_game(export_path)

    def test_rejects_symlink_escape_from_games_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        games_dir = tmp_path / "website" / "public" / "games"
        outside_path = tmp_path / "outside" / "game_test_001.json5.gz"
        symlink_path = games_dir / "game_test_001.json5.gz"
        monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", games_dir)
        monkeypatch.setattr(
            blunder_eval_common.tempfile,
            "gettempdir",
            lambda: str(tmp_path / "system-temp"),
        )
        _write_export(outside_path)
        symlink_path.parent.mkdir(parents=True, exist_ok=True)
        symlink_path.symlink_to(outside_path)

        with pytest.raises(AssertionError, match="must stay under"):
            blunder_eval_common.load_game(symlink_path)


# --- compute_aftermath_index ---


def _snap(seq: int = 0, ts: str | None = None) -> Snapshot:
    """Build a minimal Snapshot for aftermath index tests."""
    return Snapshot(
        seq=seq,
        turn=1,
        phase=None,
        step=None,
        active_player=None,
        priority_player=None,
        players=[],
        stack=[],
        ts=ts,
    )


class TestComputeAftermathIndex:
    def test_with_action_seq(self) -> None:
        snapshots = [
            _snap(seq=1),
            _snap(seq=5),
            _snap(seq=10),
        ]
        decision = {"snapshot_index": 0, "action_seq": 4}
        assert compute_aftermath_index(decision, snapshots) == 1

    def test_exact_seq_match(self) -> None:
        snapshots = [
            _snap(seq=1),
            _snap(seq=5),
        ]
        # action_seq=5, we need strictly greater, so snapshot seq=5 is not > 5
        decision = {"snapshot_index": 0, "action_seq": 4}
        assert compute_aftermath_index(decision, snapshots) == 1

    def test_no_action_seq(self) -> None:
        snapshots = [_snap(seq=1)]
        decision = {"snapshot_index": 0}
        # No action_seq -> falls back to snapshot_index + 1
        assert compute_aftermath_index(decision, snapshots) == 0

    def test_action_seq_beyond_all_snapshots(self) -> None:
        snapshots = [
            _snap(seq=1),
            _snap(seq=2),
        ]
        decision = {"snapshot_index": 0, "action_seq": 99}
        # No snapshot > action_seq, falls back to snapshot_index + 1
        assert compute_aftermath_index(decision, snapshots) == 1

    def test_starts_from_snapshot_index(self) -> None:
        """Search starts from decision's snapshot_index, not from 0."""
        snapshots = [
            _snap(seq=1),
            _snap(seq=3),
            _snap(seq=5),
            _snap(seq=7),
        ]
        decision = {"snapshot_index": 2, "action_seq": 6}
        # Should find snapshot 3 (seq=7 > 6), starting search from index 2
        assert compute_aftermath_index(decision, snapshots) == 3


# --- reverse_map_annotations ---


class TestReverseMapAnnotations:
    def _make_decision(self, idx: int, snap_idx: int, player: str) -> dict:
        return {
            "index": idx,
            "snapshot_index": snap_idx,
            "player": player,
        }

    def test_direct_mapping(self) -> None:

        decisions = [
            self._make_decision(0, 2, "Alice"),
        ]
        annotations = [_ann(0, "Alice")]
        mapping = reverse_map_annotations(annotations, decisions)
        assert mapping == {0: 0}

    def test_multiple_annotations(self) -> None:

        decisions = [
            self._make_decision(0, 1, "Alice"),
            self._make_decision(1, 5, "Alice"),
        ]
        annotations = [_ann(0, "Alice"), _ann(1, "Alice")]
        mapping = reverse_map_annotations(annotations, decisions)
        assert mapping == {0: 0, 1: 1}

    def test_player_mismatch_raises(self) -> None:

        decisions = [
            self._make_decision(0, 2, "Alice"),
        ]
        annotations = [_ann(0, "Bob")]
        with pytest.raises(AssertionError, match="does not match"):
            reverse_map_annotations(annotations, decisions)

    def test_missing_decision_index_prevented_by_construction(self) -> None:
        """Annotation dataclass requires decision_index — can't construct without it."""
        with pytest.raises(TypeError):
            Annotation(  # type: ignore[call-arg]
                player="Alice",
                type="blunder",
                severity="minor",
                description="",
                action_taken="",
                better_line="",
            )


# --- decision_index ---


class TestDecisionIndex:
    def test_reads_canonical_index_field(self) -> None:
        assert decision_index({"index": 7}) == 7

    def test_reads_decision_index_alias(self) -> None:
        assert decision_index({"decision_index": 7}) == 7


class TestEntryConstructors:
    def test_seed_entry(self) -> None:
        entry = make_seed_entry(14)
        assert entry == {"decision_index": 14}

    def test_seed_entry_only_has_decision_index(self) -> None:
        entry = make_seed_entry(0)
        assert list(entry.keys()) == ["decision_index"]


# --- lookup_annotation_for_decision ---


def _ann(
    decision_index: int,
    player: str,
    *,
    severity: str = "minor",
    description: str = "",
    action_taken: str = "",
    better_line: str = "",
    snapshot_index: int | None = None,
) -> Annotation:
    """Create a minimal Annotation for testing."""
    return Annotation(
        decision_index=decision_index,
        player=player,
        type="blunder",
        severity=severity,
        description=description,
        action_taken=action_taken,
        better_line=better_line,
        snapshot_index=snapshot_index,
    )


class TestLookupAnnotationForDecision:
    def test_exact_match(self) -> None:

        decision = {
            "index": 0,
            "snapshot_index": 2,
            "player": "Alice",
        }
        annotations = [_ann(0, "Alice", severity="minor", description="bad play")]
        result = lookup_annotation_for_decision(decision, annotations)
        assert result is not None
        assert result.severity == "minor"

    def test_no_match_wrong_decision(self) -> None:

        decision = {
            "index": 0,
            "snapshot_index": 2,
            "player": "Alice",
        }
        annotations = [_ann(1, "Bob")]
        result = lookup_annotation_for_decision(decision, annotations)
        assert result is None

    def test_no_match_different_index(self) -> None:

        decision = {
            "index": 0,
            "snapshot_index": 2,
            "player": "Alice",
        }
        annotations = [_ann(3, "Alice")]
        result = lookup_annotation_for_decision(decision, annotations)
        assert result is None

    def test_empty_annotations(self) -> None:

        decision = {
            "index": 0,
            "snapshot_index": 0,
            "player": "Alice",
        }
        result = lookup_annotation_for_decision(decision, [])
        assert result is None

    def test_matches_decision_index_even_if_snapshot_index_differs(self) -> None:

        decision = {
            "index": 1,
            "snapshot_index": 2,
            "player": "Alice",
        }
        annotations = [_ann(1, "Alice", snapshot_index=0)]
        result = lookup_annotation_for_decision(decision, annotations)
        assert result is not None
        assert result.decision_index == 1


# --- merge_into_ground_truth ---


class TestMergeIntoGroundTruth:
    def test_merge_new_entries(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("magebench.analysis.blunder.blunder_eval_common.GROUND_TRUTH_DIR", tmp_path)

        entries = [
            {"decision_index": 0},
            {"decision_index": 1},
        ]
        added = merge_into_ground_truth(VALID_GAME_ID, entries)
        assert added == 2

        loaded = load_game_ground_truth(VALID_GAME_ID)
        assert len(loaded) == 2

    def test_merge_preserves_existing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("magebench.analysis.blunder.blunder_eval_common.GROUND_TRUTH_DIR", tmp_path)

        # The same fixture is verified against the replay's clipboard export in Vitest.
        batch = json.loads((Path(__file__).parent / "fixtures" / "blunder_review.json").read_text())
        existing = batch[VALID_GAME_ID]
        save_game_ground_truth(VALID_GAME_ID, existing)

        # Try to merge an entry with the same decision_index
        new_entries = [
            {"decision_index": 0},
            {"decision_index": 1},
        ]
        added = merge_into_ground_truth(VALID_GAME_ID, new_entries)
        assert added == 1  # Only decision_index=1 was new

        loaded = load_game_ground_truth(VALID_GAME_ID)
        assert loaded == [existing[0], {"decision_index": 1}, existing[1]]
        assert blunder_eval_common.load_ground_truth() == {VALID_GAME_ID: loaded}

    def test_merge_deduplicates_new(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("magebench.analysis.blunder.blunder_eval_common.GROUND_TRUTH_DIR", tmp_path)

        # Two new entries for same decision_index — keeps first
        entries = [
            {"decision_index": 5},
            {"decision_index": 5},
        ]
        added = merge_into_ground_truth(VALID_GAME_ID, entries)
        assert added == 1

        loaded = load_game_ground_truth(VALID_GAME_ID)
        assert len(loaded) == 1

    def test_merge_empty_new(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("magebench.analysis.blunder.blunder_eval_common.GROUND_TRUTH_DIR", tmp_path)

        existing = [{"decision_index": 0}]
        save_game_ground_truth(VALID_GAME_ID, existing)

        added = merge_into_ground_truth(VALID_GAME_ID, [])
        assert added == 0


class TestDefaultBlunderDataPaths:
    def test_defaults_point_at_migrated_blunder_package_data(self) -> None:
        module_dir = Path(blunder_eval_common.__file__).resolve().parent
        ground_truth_dir = blunder_eval_common.GROUND_TRUTH_DIR
        baseline_path = blunder_eval_common.BASELINE_PATH
        expected_ground_truth_dir = module_dir / "ground_truth"
        expected_baseline_path = module_dir / "blunder_baseline.json"

        assert ground_truth_dir == expected_ground_truth_dir
        assert baseline_path == expected_baseline_path


# --- Baseline derivation ---


class TestBaselineDerivation:
    """Test the logic for matching game annotations to ground truth plays."""

    def test_detected_play(self) -> None:
        """An annotation matching the decision index = detected."""
        decision = {
            "index": 0,
            "snapshot_index": 2,
            "player": "Alice",
        }

        annotations = [_ann(0, "Alice", severity="moderate", description="bad")]
        match = lookup_annotation_for_decision(decision, annotations)
        assert match is not None

    def test_undetected_play(self) -> None:
        """No annotation with matching decision index = not detected."""
        decision = {
            "index": 1,
            "snapshot_index": 3,
            "player": "Bob",
        }

        annotations = [_ann(0, "Alice", severity="moderate", description="bad")]
        match = lookup_annotation_for_decision(decision, annotations)
        assert match is None


# These choose_action timestamps come from the original audit exports at
# b685af994e and e3c26113b5. The v2 migration renumbered decisions.
@pytest.mark.parametrize(
    ("game_number", "expected"),
    [
        (6, {14: "09:29:23.574", 56: "09:38:40.434", 71: "09:41:51.554"}),
        (7, {43: "09:37:41.074"}),
        (8, {58: "09:38:56.775", 64: "09:40:06.512", 67: "09:41:31.609", 136: "09:58:58.478", 158: "10:05:28.213"}),
    ],
)
def test_reviewed_actions_after_export_migration(game_number: int, expected: dict[int, str]) -> None:
    game_id = f"game_20260219_091818_g{game_number}"
    game = load_game(game_path_for_id(game_id))
    assert game.decisions is not None
    reviewed = {e["decision_index"] for e in load_game_ground_truth(game_id) if e.get("verdict")}
    for index, time in expected.items():
        assert index in reviewed
        decision = game.decisions[index]
        actions = [
            event.ts
            for i in decision.llm_event_indices
            if isinstance(event := game.llm_events[i], ToolCallEvent) and event.tool == "choose_action"
        ]
        assert actions == [f"2026-02-19T{time}-08:00"]


class TestEvalComparison:
    @pytest.mark.parametrize(
        ("verdict", "baseline", "detected", "fp", "fn", "delta_fp", "delta_fn"),
        [
            ("blunder", True, True, 0, 0, 0, 0),
            ("not_blunder", False, False, 0, 0, 0, 0),
            ("not_blunder", False, True, 1, 0, 1, 0),
            ("blunder", False, True, 0, 0, 0, -1),
            ("blunder", True, False, 0, 1, 0, 1),
        ],
    )
    def test_shared_play(
        self, *, verdict: str, baseline: bool, detected: bool, fp: int, fn: int, delta_fp: int, delta_fn: int
    ) -> None:
        comparison = compare_results(
            {"g:0": {"detected": detected}},
            {"g:0": {"detected": baseline}},
            {"g": [{"decision_index": 0, "verdict": verdict}]},
        )
        assert comparison["total_validated"] == comparison["total_compared"] == 1
        assert comparison["false_positives"] == fp
        assert comparison["false_negatives"] == fn
        assert comparison["delta_fp"] == delta_fp
        assert comparison["delta_fn"] == delta_fn
        assert bool(comparison["details"]) == (baseline != detected)

    def test_only_compare_shared_plays(self, capsys: pytest.CaptureFixture[str]) -> None:
        # A model scored #67 after the migration, when it already denoted
        # the play originally audited at #49. It never scored #136.
        truth = {
            "g": [
                {"decision_index": 67, "verdict": "not_blunder"},
                {"decision_index": 136, "verdict": "blunder"},
                {"decision_index": 158, "verdict": "not_blunder"},
                {"decision_index": 159, "verdict": "questionable"},
                {"decision_index": 160},
            ]
        }
        comparison = compare_results(
            {"g:67": {"detected": False}, "g:136": {"detected": False}, "g:158": {"detected": True}},
            {"g:67": {"detected": True}, "g:49": {"detected": False}},
            truth,
        )
        assert comparison["total_validated"] == 3
        assert comparison["false_positives"] == comparison["false_negatives"] == 1
        assert comparison["total_compared"] == 1
        assert comparison["baseline_false_negatives"] == 0
        assert comparison["delta_fp"] == -1
        assert comparison["delta_fn"] == 0
        assert [entry["play_key"] for entry in comparison["details"]] == ["g:67"]
        print_report(comparison)
        report = capsys.readouterr().out
        assert "Baseline coverage: 1 of 3" in report
        assert "FP: -1 (1 -> 0)" in report
        assert "FN: +0 (0 -> 0)" in report

    def test_no_overlap_has_no_delta(self, capsys: pytest.CaptureFixture[str]) -> None:
        comparison = compare_results(
            {"g:1": {"detected": True}}, {}, {"g": [{"decision_index": 1, "verdict": "blunder"}]}
        )
        assert comparison["total_compared"] == 0
        assert not comparison["details"]
        print_report(comparison)
        report = capsys.readouterr().out
        assert "Baseline coverage: 0 of 1" in report
        assert "Delta" not in report

    def test_missing_eval_result_is_an_error(self) -> None:
        with pytest.raises(AssertionError, match="Missing eval result for g:1"):
            compare_results({}, {}, {"g": [{"decision_index": 1, "verdict": "blunder"}]})

    def test_invalid_baseline_is_an_error(self) -> None:
        with pytest.raises(AssertionError, match="baseline result for g:1 missing bool"):
            compare_results(
                {"g:1": {"detected": True}}, {"g:1": {}}, {"g": [{"decision_index": 1, "verdict": "blunder"}]}
            )
