"""One table owns its seats and replay threads until teardown completes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from threading import Event
from unittest.mock import create_autospec

import httpx2
import pytest

from magebench.orchestration.game_service import GameService
from magebench.pilot.pilot_bridge import ToolResult
from tests import golden_helpers as golden
from tests.golden_test_identities import GoldenTestIdentity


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


def test_script_exhaustion_requires_confirmed_concession(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = create_autospec(golden.BridgeSession, instance=True)
    bridge.list_tool_defs.return_value = []
    bridge.execute_tool.return_value = ToolResult("Rejected", {"success": False})

    async def exhaust_script(**kwargs):
        await kwargs["client"].chat.completions.create(messages=[{"role": "user", "content": "first choice"}])

    monkeypatch.setattr(golden, "run_pilot_loop", exhaust_script)
    with pytest.raises(RuntimeError, match="Alice did not confirm game end"):
        golden._run_pilot_on_bridge(bridge, [{"name": "pass_priority"}], tmp_path, "Alice", "deck.dck")
    bridge.execute_tool.assert_called_once_with("concede", timeout=golden.CONCEDE_TIMEOUT_SECONDS)
    assert not (tmp_path / "Alice_golden_prompt.json").exists()


@pytest.mark.parametrize(
    "failure",
    [{"success": False}, {"error": "Index 0 is out of range"}, {"error_code": "index_out_of_range"}],
)
def test_scripted_opponent_stops_at_rejected_call(failure: dict) -> None:
    bridge = create_autospec(golden.BridgeSession, instance=True)
    bridge.execute_tool.return_value = ToolResult("Rejected", failure)
    with pytest.raises(AssertionError, match=r"Scripted opponent choose_action.*'choice': '0'") as exc:
        golden._run_scripted_opponent(
            bridge,
            [
                {"name": "choose_action", "arguments": {"choice": "0"}},
                {"name": "choose_action", "arguments": {"choice": "yes"}},
            ],
        )
    assert repr(failure) in str(exc.value)
    bridge.execute_tool.assert_called_once_with("choose_action", {"choice": "0"})


class Scenario:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.game_dir = tmp_path / "game"
        self.identity = GoldenTestIdentity.from_case_id("test")
        self.events: list[str] = []
        self.errors: dict[str, Exception] = {}
        self.cancelled = Event()
        self.status = "completed"
        self.final_seq = 7
        self.winner: str | None = "Bob"
        self.observed_stack = [{"id": "p23"}]
        self.observed_library = 0
        self.observed_graveyard: list[dict] = []
        self.service = GameService(123, "http://127.0.0.1:1234", "secret")
        monkeypatch.setattr(httpx2, "request", self.request)
        monkeypatch.setattr(golden, "_run_pilot_on_bridge", lambda *_: [{"role": "assistant"}])
        monkeypatch.setattr(golden, "_run_opponent_autopass", lambda *_: None)
        monkeypatch.setattr(golden, "record_rss_snapshot", lambda *_: None)
        monkeypatch.setattr(golden, "build_export", lambda *_: {})
        monkeypatch.setattr(golden, "assert_golden_prompt", lambda *_, **_kw: self.record("compare"))
        monkeypatch.setattr(golden, "assert_golden_export", lambda *_, **_kw: self.record("export"))

    def record(self, event: str) -> None:
        self.events.append(event)
        if event in self.errors:
            raise self.errors[event]

    def request(self, method, url, *, headers, json, timeout, trust_env):
        assert headers == {"Authorization": "Bearer secret"}
        assert not trust_env
        assert timeout > 0
        path = url.removeprefix(self.service.url)
        if method == "POST":
            self.record("create")
            assert path == "/games"
            assert json["gameDir"] == str(self.game_dir)
            assert json["skipInitShuffling"] is True
            assert json["matchTimeLimit"] == "NONE"
            assert json["matchBufferTime"] == "NONE"
            assert json["customStartLife"] == 0
            assert json["choosingPlayer"] == self.identity.player_a_name
            self.game_dir.mkdir()
            seats = []
            for i, (player, deck) in enumerate(zip(json["players"], ("a", "b"), strict=True)):
                assert player["deck"] == str(golden.REPO_ROOT / deck)
                seats.append({"name": player["name"], "login": f"login_{i}", "endpoint": f"http://seat/{i}"})
            return httpx2.Response(
                201,
                json={
                    "gameId": "game",
                    "xmageGameId": "xmage",
                    "status": "running",
                    "seats": seats,
                    "watchCommand": "uv run mage-watch '/table one' game",
                },
            )
        if method == "DELETE":
            self.record("cancel")
            self.cancelled.set()
            assert path == "/games/game"
            return httpx2.Response(200, json={"status": "cancelled"})
        assert method == "GET"
        assert path.startswith("/games/game/await?timeout=")
        self.record("await")
        if self.status == "completed":
            self._write_logs()
        return httpx2.Response(200, json={"status": self.status, "winner": None, "error": "game error"})

    def _write_logs(self) -> None:
        players = [
            {"name": name, "life": 20, "hand": [], "battlefield": [], "graveyard": []} for name in ("Alice", "Bob")
        ]
        server = {
            "type": "game_end",
            "winner": self.winner,
            "life_totals": {"Alice": 20, "Bob": 20},
            "state": {"players": [dict(p, library_size=0) for p in players], "stack": [{"id": "p23"}]},
        }
        (self.game_dir / "server_game_events.jsonl").write_text(json.dumps(server) + "\n")
        view = {
            "type": "state_snapshot",
            "seq": 1,
            "game_seq": 7,
            "players": [dict(p, library_count=0) for p in players],
            "stack": self.observed_stack,
        }
        view["players"][0].update(library_count=self.observed_library, graveyard=self.observed_graveyard)
        message = "Game is a draw" if self.winner is None else "Player Bob is the winner"
        end = {"type": "game_over", "seq": 2, "game_seq": 7, "message": message}
        (self.game_dir / "game_events.jsonl").write_text(json.dumps(view) + "\n" + json.dumps(end) + "\n")
        for i in range(2):
            (self.game_dir / f"seat-{i}.jsonl").write_text(
                '{"method":"START_GAME","gameId":"xmage"}\n{"method":"GAME_OVER","gameId":"xmage"}\n'
            )
            final = {"state": {"game_seq": self.final_seq}}
            (self.game_dir / f"seat-{i}-final.json").write_text(json.dumps(final))

    def run(self, *, check_export=None) -> golden.GoldenResult:
        return golden.run_golden_scenario(
            self.service, self.identity, self.game_dir, deck_a="a", deck_b="b", script_a=[], check_export=check_export
        )


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, monkeypatch)


def test_service_releases_before_comparisons(scenario: Scenario, capsys: pytest.CaptureFixture[str]) -> None:
    assert scenario.run().prompt == [{"role": "assistant"}]
    assert "Watch game: uv run mage-watch '/table one' game" in capsys.readouterr().out
    assert scenario.events == ["create", "await", "compare", "export"]


def test_invalid_replay_cannot_update_any_golden(scenario: Scenario) -> None:
    def check_export(_game):
        raise AssertionError("wrong decision")

    with pytest.raises(AssertionError, match="wrong decision"):
        scenario.run(check_export=check_export)
    assert scenario.events == ["create", "await"]


def test_final_player_sequence_must_match_observer(scenario: Scenario) -> None:
    scenario.final_seq = 6
    with pytest.raises(AssertionError, match=r"seat-0-final\.json"):
        scenario.run()
    assert scenario.events == ["create", "await"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("observed_library", 4, "library"),
        ("observed_graveyard", [{"name": "Ancient Stirrings"}], "zones"),
        ("observed_stack", [], "stack"),
        ("observed_stack", [{"id": "p24"}], "stack"),
    ],
)
def test_final_observer_mismatch_prevents_golden_updates(scenario: Scenario, field, value, message) -> None:
    setattr(scenario, field, value)
    with pytest.raises(AssertionError, match=message):
        scenario.run()
    assert scenario.events == ["create", "await"]


def test_observer_agrees_on_draw(scenario: Scenario) -> None:
    scenario.winner = None
    assert scenario.run().observer_events[-1]["message"] == "Game is a draw"


@pytest.mark.parametrize(
    ("failed", "cleanup"),
    [("create", []), ("await", ["cancel"]), ("compare", []), ("export", [])],
)
def test_failure_releases_only_active_game_once(scenario: Scenario, failed: str, cleanup: list[str]) -> None:
    scenario.errors[failed] = RuntimeError("table failed")
    with pytest.raises(RuntimeError, match="table failed"):
        scenario.run()
    assert scenario.events[scenario.events.index(failed) + 1 :] == cleanup


@pytest.mark.parametrize("status", ["cancelled", "failed"])
def test_no_export_of_unsuccessful_game(scenario: Scenario, status: str) -> None:
    scenario.status = status
    with pytest.raises(RuntimeError, match=f"{status}: game error"):
        scenario.run()
    assert scenario.events == ["create", "await"]


def test_opponent_failure_cancels_and_drains_blocked_pilot(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    pilot_started = Event()
    pilot_exited = Event()

    def pilot(*_args) -> None:
        pilot_started.set()
        assert scenario.cancelled.wait(5)
        pilot_exited.set()

    def opponent(*_args) -> None:
        assert pilot_started.wait(5)
        raise RuntimeError("bridge RPC timed out")

    monkeypatch.setattr(golden, "_run_pilot_on_bridge", pilot)
    monkeypatch.setattr(golden, "_run_opponent_autopass", opponent)
    with pytest.raises(RuntimeError, match="bridge RPC timed out"):
        scenario.run()
    assert pilot_exited.is_set()
    assert scenario.events == ["create", "cancel"]


def test_cleanup_reports_errors_without_masking_replay_failure(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    def pilot(*_args) -> None:
        raise RuntimeError("replay failed")

    monkeypatch.setattr(golden, "_run_pilot_on_bridge", pilot)
    scenario.errors["cancel"] = RuntimeError("release failed")
    with pytest.raises(RuntimeError, match="replay failed") as excinfo:
        scenario.run()
    assert scenario.events == ["create", "cancel"]
    assert "release failed" in excinfo.value.__notes__[0]
