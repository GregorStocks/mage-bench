"""Unit tests for golden bridge JVM lifecycle helpers."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest

from tests import golden_helpers
from tests.golden_helpers import BridgeLogOffsets, BridgeManager


def _make_manager(tmp_path: Path, label: str = "bridge") -> BridgeManager:
    return BridgeManager(
        server="localhost",
        port=17171,
        project_root=tmp_path,
        username="TestPlayer",
        label=label,
    )


class TestBridgeLogRotation:
    def test_prepare_live_log_path_rotates_existing_live_log(self, tmp_path: Path) -> None:
        manager = _make_manager(tmp_path)
        log_dir = tmp_path / "tmp" / "golden-bridge"
        log_dir.mkdir(parents=True)
        live_log = log_dir / "bridge.log"

        live_log.write_text("first run\n", encoding="utf-8")
        next_live_log = manager._prepare_live_log_path()

        assert next_live_log == live_log
        assert not live_log.exists()
        assert (log_dir / "bridge.1.log").read_text(encoding="utf-8") == "first run\n"

        live_log.write_text("second run\n", encoding="utf-8")
        manager._prepare_live_log_path()

        assert (log_dir / "bridge.2.log").read_text(encoding="utf-8") == "second run\n"

    def test_prepare_live_log_path_rotates_jsonl_artifacts(self, tmp_path: Path) -> None:
        manager = _make_manager(tmp_path)
        log_dir = tmp_path / "tmp" / "golden-bridge"
        log_dir.mkdir(parents=True)
        live_log = log_dir / "bridge-events.jsonl"

        live_log.write_text('{"method":"GAME_SELECT"}\n', encoding="utf-8")
        next_live_log = manager._prepare_live_log_path("bridge-events.jsonl")

        assert next_live_log == live_log
        assert not live_log.exists()
        assert (log_dir / "bridge-events.1.jsonl").read_text(encoding="utf-8") == '{"method":"GAME_SELECT"}\n'

    def test_start_passes_bridge_jsonl_log_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        manager = _make_manager(tmp_path)
        captured_props: dict[str, str] = {}

        class _FakePortReservation:
            port = 19042

            def release(self) -> None:
                pass

        class _FakePopen:
            pid = 12345

        class _FakeBridgeSession:
            def __init__(self, _url: str) -> None:
                pass

            def initialize(self) -> None:
                pass

        def _fake_build_java_cmd(
            _classpath: str,
            _main_class: str,
            system_props: dict[str, str],
            **_kwargs,
        ) -> list[str]:
            captured_props.update(system_props)
            return ["java", "-version"]

        monkeypatch.setattr(
            golden_helpers,
            "find_available_port",
            lambda *_args, **_kwargs: nullcontext(_FakePortReservation()),
        )
        monkeypatch.setattr(
            golden_helpers,
            "compute_module_classpath",
            lambda *_args, **_kwargs: "/fake/classpath",
        )
        monkeypatch.setattr(golden_helpers, "_build_java_cmd", _fake_build_java_cmd)
        monkeypatch.setattr(golden_helpers, "wait_for_port", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(golden_helpers, "BridgeSession", _FakeBridgeSession)
        monkeypatch.setattr(golden_helpers.subprocess, "Popen", lambda *_args, **_kwargs: _FakePopen())

        monkeypatch.setattr(golden_helpers, "register_observed_process", lambda *_: None)
        monkeypatch.setattr(golden_helpers, "record_registered_rss_snapshot", lambda *_: None)
        manager.start({"DISPLAY": ":41"})

        assert captured_props["xmage.bridge.bridgelog"] == str(
            tmp_path / "tmp" / "golden-bridge" / "bridge-events.jsonl"
        )


def test_worker_reuses_session_but_separates_seats_and_failed_case_logs(tmp_path: Path) -> None:
    manager = _make_manager(tmp_path)
    manager.session = golden_helpers.BridgeSession("http://unused")
    log_path = manager._prepare_live_log_path()
    event_path = manager._prepare_live_log_path("bridge-events.jsonl")
    log_path.write_text("startup\n")
    event_path.write_text("")

    def abort_first() -> None:
        with manager.seat("first", "a") as first:
            sessions.append(first)
            log_path.write_text("startup\none\n")
            event_path.write_text("event one\n")
            raise RuntimeError("aborted")

    sessions = []
    with pytest.raises(RuntimeError, match="aborted"):
        abort_first()
    (first,) = sessions
    with manager.seat("second", "b") as second:
        assert second.session is first.session
        assert first.login == second.login
        assert first.player_name != second.player_name
        log_path.write_text("startup\none\ntwo\n")
        event_path.write_text("event one\nevent two\n")
    assert log_path.with_name("a.bridge.log").read_text() == "one\n"
    assert log_path.with_name("b.bridge.log").read_text() == "two\n"
    assert event_path.with_name("b.bridge-events.jsonl").read_text() == "event two\n"


def test_spectator_logs_are_sliced_even_when_case_aborts(tmp_path: Path) -> None:
    log_path = tmp_path / "spectator.log"
    log_path.write_text("startup\n")
    observer = golden_helpers.SpectatorProcess(log_path, health_port=1234)

    def abort_first() -> None:
        with observer.case_log("one"):
            log_path.write_text("startup\nfirst\n")
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        abort_first()
    with observer.case_log("two"):
        log_path.write_text("startup\nfirst\nsecond\n")
    assert (tmp_path / "one.spectator.log").read_text() == "first\n"
    assert (tmp_path / "two.spectator.log").read_text() == "second\n"


class TestPerTestSnapshots:
    def test_capture_log_offsets_tracks_live_log_sizes(self, tmp_path: Path) -> None:
        manager = _make_manager(tmp_path)
        log_dir = tmp_path / "tmp" / "golden-bridge"
        log_dir.mkdir(parents=True)
        bridge_log = log_dir / "bridge.log"
        event_log = log_dir / "bridge-events.jsonl"
        bridge_log.write_text("session start\n", encoding="utf-8")
        event_log.write_text('{"method":"GAME_SELECT"}\n', encoding="utf-8")
        manager._current_log_path = bridge_log
        manager._current_event_log_path = event_log

        offsets = manager.capture_log_offsets()

        assert offsets == BridgeLogOffsets(
            bridge_log_path=bridge_log,
            bridge_log_offset=len(b"session start\n"),
            bridge_event_log_path=event_log,
            bridge_event_log_offset=len(b'{"method":"GAME_SELECT"}\n'),
        )

    def test_write_test_log_snapshots_slices_only_current_test_bytes(self, tmp_path: Path) -> None:
        manager = _make_manager(tmp_path)
        log_dir = tmp_path / "tmp" / "golden-bridge"
        log_dir.mkdir(parents=True)
        bridge_log = log_dir / "bridge.log"
        event_log = log_dir / "bridge-events.jsonl"
        bridge_log.write_text("before\n", encoding="utf-8")
        event_log.write_text('{"method":"OLD"}\n', encoding="utf-8")
        manager._current_log_path = bridge_log
        manager._current_event_log_path = event_log

        offsets = manager.capture_log_offsets()
        bridge_log.write_text("before\nafter\n", encoding="utf-8")
        event_log.write_text('{"method":"OLD"}\n{"method":"NEW"}\n', encoding="utf-8")

        bridge_snapshot, event_snapshot = manager.write_test_log_snapshots("mana drain/fact or fiction", offsets)

        assert bridge_snapshot == log_dir / "mana_drain_fact_or_fiction.bridge.log"
        assert bridge_snapshot.read_text(encoding="utf-8") == "after\n"
        assert event_snapshot == log_dir / "mana_drain_fact_or_fiction.bridge-events.jsonl"
        assert event_snapshot.read_text(encoding="utf-8") == '{"method":"NEW"}\n'

    def test_write_test_log_snapshots_sanitizes_names_and_handles_empty_event_log(self, tmp_path: Path) -> None:
        manager = _make_manager(tmp_path)
        log_dir = tmp_path / "tmp" / "golden-bridge"
        log_dir.mkdir(parents=True)
        bridge_log = log_dir / "bridge.log"
        event_log = log_dir / "bridge-events.jsonl"
        bridge_log.write_text("current\n", encoding="utf-8")
        event_log.write_bytes(b"")
        manager._current_log_path = bridge_log
        manager._current_event_log_path = event_log

        offsets = manager.capture_log_offsets()
        bridge_log.write_text("current\nnext\n", encoding="utf-8")

        bridge_snapshot, event_snapshot = manager.write_test_log_snapshots("!combat??", offsets)

        assert bridge_snapshot.name == "combat.bridge.log"
        assert bridge_snapshot.read_text(encoding="utf-8") == "next\n"
        assert event_snapshot.name == "combat.bridge-events.jsonl"
        assert event_snapshot.read_text(encoding="utf-8") == ""
