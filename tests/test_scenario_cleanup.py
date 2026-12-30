"""One table owns its seats and replay threads until teardown completes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from threading import Event
from unittest.mock import create_autospec

import pytest

from tests import golden_helpers as golden


def test_mid_script_cancellation_propagates_and_closes_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = create_autospec(golden.BridgeSession, instance=True)
    bridge.list_tool_defs.return_value = []

    async def cancel_during_tool(**kwargs):
        await kwargs["client"].chat.completions.create(messages=[{"role": "user", "content": "first choice"}])
        raise asyncio.CancelledError("cancelled mid-script")

    monkeypatch.setattr(golden, "run_pilot_loop", cancel_during_tool)
    script = [{"name": "pass_priority"}, {"name": "choose_action", "arguments": {"index": 0}}]
    with pytest.raises(asyncio.CancelledError, match="cancelled mid-script"):
        golden._run_pilot_on_bridge(bridge, script, tmp_path, "Alice", "deck.dck")
    assert not (tmp_path / "Alice_golden_prompt.json").exists()
    events = [json.loads(line) for line in (tmp_path / "Alice_llm.jsonl").read_text().splitlines()]
    assert [event["type"] for event in events] == ["game_start", "game_end"]


class Scenario:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.events: list[str] = []
        self.errors: dict[str, Exception] = {}
        self.games = {"a": "game", "b": "game"}
        self.conceded = Event()
        self.observer = create_autospec(golden.SpectatorProcess, instance=True)
        self.observer.create_table.side_effect = lambda *_: self.record("create") or "table"
        self.observer.start_match.side_effect = lambda *_: self.record("start")
        self.observer.watch.side_effect = lambda *_: self.record("watch")
        self.observer.wait_for_game_end.side_effect = lambda *_: self.record("end")
        self.observer.finish_game.side_effect = lambda *_: self.record("finish")
        monkeypatch.setattr(golden, "_run_pilot_on_bridge", lambda *_: [{"role": "assistant"}])
        monkeypatch.setattr(golden, "_run_opponent_autopass", lambda *_: None)
        monkeypatch.setattr(golden, "record_registered_rss_snapshot", lambda *_: None)
        monkeypatch.setattr(golden, "build_export", lambda *_: {})
        monkeypatch.setattr(golden, "assert_golden_prompt", lambda *_, **_kw: self.record("compare"))
        monkeypatch.setattr(golden, "assert_golden_export", lambda *_, **_kw: self.record("export"))

    def record(self, event: str) -> None:
        self.events.append(event)
        if event in self.errors:
            raise self.errors[event]

    def seat(self, role: str) -> golden.GoldenSeat:
        def call_tool(name: str, arguments: dict | None = None, timeout: int | None = None) -> str:
            self.record(f"{role}.{name}")
            if name == "join_table":
                assert arguments == {"table_id": "table", "deck_path": str(self.root / role), "player_name": role}
                return '{"joined": true}'
            if name == "await_game_start":
                assert arguments == {"table_id": "table"}
                return json.dumps({"game_id": self.games[role]})
            assert name == "concede"
            assert timeout == golden.CONCEDE_TIMEOUT_SECONDS
            self.conceded.set()
            return '{"success": true}'

        session = create_autospec(golden.BridgeSession, instance=True)
        session.call_tool.side_effect = call_tool
        return golden.GoldenSeat(role, f"{role}_login", role, session)

    def run(self) -> list[dict]:
        return golden.run_golden_scenario(
            server="localhost",
            port=17171,
            project_root=self.root,
            game_dir=self.root / "game",
            deck_a="a",
            deck_b="b",
            script_a=[],
            golden_name="case",
            bridge_a=self.seat("a"),
            bridge_b=self.seat("b"),
            spectator=self.observer,
        )


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, monkeypatch)


def test_existing_case_directory_fails_before_creating_table(scenario: Scenario) -> None:
    (scenario.root / "game").mkdir()
    with pytest.raises(FileExistsError):
        scenario.run()
    assert not scenario.events


def test_seats_join_before_start_and_observer_finishes_before_export(scenario: Scenario) -> None:
    assert scenario.run() == [{"role": "assistant"}]
    scenario.observer.watch.assert_called_once_with(scenario.root / "game", "table", "game")
    assert scenario.events == [
        "create",
        "a.join_table",
        "b.join_table",
        "start",
        "a.await_game_start",
        "b.await_game_start",
        "watch",
        "a.concede",
        "end",
        "b.concede",
        "finish",
        "compare",
        "export",
    ]


@pytest.mark.parametrize(
    ("failed", "cleanup"),
    [
        ("create", []),
        ("a.join_table", ["finish"]),
        ("b.join_table", ["a.concede", "finish"]),
        ("start", ["a.concede", "b.concede", "finish"]),
        ("a.await_game_start", ["a.concede", "b.concede", "finish"]),
        ("watch", ["a.concede", "b.concede", "finish"]),
        ("end", ["b.concede", "finish"]),
        ("a.concede", ["b.concede", "finish"]),
        ("b.concede", ["finish"]),
        ("finish", []),
    ],
)
def test_failure_releases_only_acquired_resources_once(scenario: Scenario, failed: str, cleanup: list[str]) -> None:
    scenario.errors[failed] = RuntimeError("table failed")
    with pytest.raises(RuntimeError, match="table failed"):
        scenario.run()
    assert scenario.events[scenario.events.index(failed) + 1 :] == cleanup


def test_mismatched_game_aborts_before_watch(scenario: Scenario) -> None:
    scenario.games["b"] = "last-game"
    with pytest.raises(AssertionError, match="Bridges disagree"):
        scenario.run()
    scenario.observer.watch.assert_not_called()
    assert scenario.events[-3:] == ["a.concede", "b.concede", "finish"]


def test_opponent_failure_cancels_and_drains_blocked_pilot(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    pilot_started = Event()
    pilot_exited = Event()

    def pilot(*_args) -> None:
        pilot_started.set()
        assert scenario.conceded.wait(5)
        pilot_exited.set()

    def opponent(*_args) -> None:
        assert pilot_started.wait(5)
        raise RuntimeError("bridge RPC timed out")

    monkeypatch.setattr(golden, "_run_pilot_on_bridge", pilot)
    monkeypatch.setattr(golden, "_run_opponent_autopass", opponent)
    with pytest.raises(RuntimeError, match="bridge RPC timed out"):
        scenario.run()
    assert pilot_exited.is_set()
    assert scenario.events[-3:] == ["a.concede", "b.concede", "finish"]


def test_cleanup_reports_errors_without_masking_replay_failure(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    def pilot(*_args) -> None:
        raise RuntimeError("replay failed")

    monkeypatch.setattr(golden, "_run_pilot_on_bridge", pilot)
    scenario.errors["a.concede"] = RuntimeError("concede failed")
    scenario.errors["finish"] = RuntimeError("observer failed")
    with pytest.raises(RuntimeError, match="replay failed") as excinfo:
        scenario.run()
    assert scenario.events[-3:] == ["a.concede", "b.concede", "finish"]
    assert "concede failed" in excinfo.value.__notes__[0]
    assert "observer failed" in excinfo.value.__notes__[1]
