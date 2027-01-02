"""End-to-end Python scheduling with a controlled Java service boundary."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import Mock

import httpx2
import pytest

from magebench.game.export_game import GameExportError
from magebench.orchestration import batch_coordination, game_processes, orchestrator, post_game_analysis
from magebench.orchestration.config import Config, PilotPlayer, ReplayPlayer, SleepwalkerPlayer
from magebench.orchestration.game_service import GameService, Seat, SeatStatus
from magebench.pilot.bridge_transport import SEAT_ENDPOINT

ROOT = Path(__file__).resolve().parents[1]


def _config(tmp_path: Path, name: str, *, agent: bool = False, export: bool = False) -> Path:
    config = tmp_path / f"{name}.json"
    players = [
        {"name": "Alpha", "type": "cpu", "ai": "COMPUTER_MAD", "deck": "tests/decks/two_savannah_lions.dck"},
        {"name": "Bravo", "type": "cpu", "ai": "COMPUTER_MONTE_CARLO", "deck": "tests/decks/filler_opponent.dck"},
    ]
    if agent:
        del players[0]["ai"]
        players[0].update(type="replay", script="actions.json")
    config.write_text(
        json.dumps(
            {
                "gameType": "Two Player Duel",
                "matchTimeLimit": "NONE",
                "matchBufferTime": "NONE",
                "customStartLife": 0,
                "deckType": "Constructed - Legacy",
                "skipPostGamePrompts": not export,
                "players": players,
            }
        )
    )
    return config


def _close_logs(directory: Path) -> None:
    players = json.loads((directory / "config.json").read_text())["players"]
    if players[0]["type"] == "cpu":
        players[0]["ai_class"] = "mage.player.ai.ComputerPlayerControllableProxy"
    players[1]["ai_class"] = "mage.player.ai.ComputerPlayerMCTS"
    start = json.dumps({"type": "game_start", "seq": 0, "players": players})
    (directory / "server_game_events.jsonl").write_text(start + '\n{"type":"game_end","seq":4,"winner":"Bravo"}\n')
    (directory / "game_events.jsonl").write_text('{"type":"game_over","message":"Bravo wins","seq":3}\n')


@pytest.fixture
def controller(monkeypatch):
    service = GameService(123, "http://127.0.0.1:17000", "private")
    start = Mock(return_value=nullcontext(service))
    monkeypatch.setattr(orchestrator, "start_game_service", start)
    monkeypatch.setattr(orchestrator, "generate_all_website_data", Mock())
    monkeypatch.setattr(orchestrator, "_check_regular_season_block", lambda _root: None)
    return start


def _started(directory: Path, *, seat: bool = False) -> httpx2.Response:
    directory.mkdir()
    return httpx2.Response(
        201,
        json={
            "gameId": directory.name,
            "xmageGameId": "server-id",
            "watchCommand": f"uv run mage-watch /service {directory.name}",
            "status": "running",
            "seats": [{"name": "Alpha", "login": "worker", "endpoint": "private-seat"}] if seat else [],
        },
    )


def test_mixed_batch_cancels_failed_seat_and_waits_for_closed_logs(tmp_path, controller, monkeypatch, capsys):
    single = _config(tmp_path, "human", agent=True)
    cpu = _config(tmp_path, "cpu")
    manifest = [single, cpu, single]
    config = Config(config_file=single, batch_config_files=manifest, log_dir=tmp_path, num_games=3, skip_compile=True)
    cancelled = threading.Event()
    cpu_finished = threading.Event()
    players = []

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            directory = Path(json["gameDir"])
            return _started(directory, seat=json["players"][0]["type"] == "replay")
        name = url.split("/games/")[1].split("/")[0]
        directory = tmp_path / name
        if method == "DELETE":
            assert name.endswith("_g1")
            assert cpu_finished.wait(5)
            (directory / "server_game_events.jsonl").write_text('{"type":"game_end","cancelled":true,"winner":null}\n')
            cancelled.set()
            return httpx2.Response(200, json={"status": "cancelled"})
        assert method == "GET"
        assert url.endswith("/await?timeout=1")
        if name.endswith("_g1"):
            assert cpu_finished.wait(5)
            return httpx2.Response(202, json={"status": "running"})
        _close_logs(directory)
        if name.endswith("_g2"):
            cpu_finished.set()
        return httpx2.Response(200, json={"status": "completed", "winner": "Bravo"})

    monkeypatch.setattr(Seat, "status", lambda _seat: SeatStatus("waiting"))

    def start_player(player, seat, _root, game_dir):
        assert player.name == seat.name == "Alpha"
        assert seat.endpoint == "private-seat"
        # Use a real writer that finishes after the service returns its terminal result.
        code = """
from pathlib import Path
import time
while not Path("game_events.jsonl").exists():
    time.sleep(0.01)
time.sleep(0.1)
Path("Alpha_llm.jsonl").write_text('{"type":"game_end","player":"Alpha"}\\n')
Path("Alpha_llm_trace.jsonl").write_text('{"type":"final_response"}\\n')
"""
        if game_dir.name.endswith("_g1"):
            code = "raise SystemExit(9)"
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=game_dir, start_new_session=True)
        players.append(proc)
        return closing(game_processes.RunningPlayer(seat, proc, decision_timeout=10))

    monkeypatch.setattr(httpx2, "request", http)
    monkeypatch.setattr(batch_coordination, "start_player", start_player)
    result = orchestrator.run_orchestrator(config, ROOT)

    controller.assert_called_once()
    assert controller.call_args.kwargs["tables"] == 3
    assert controller.call_args.kwargs["agents_per_table"] == 1
    assert result.exit_code == 1
    assert (result.requested, result.launched, result.completed) == (3, 3, 2)
    assert result.failures == {0: "RuntimeError: Player Alpha exited with code 9"}
    assert cancelled.is_set()
    assert all(proc.returncode is not None for proc in players)
    failed, successful, late = result.sessions
    assert failed.winner is None and not failed.completed
    assert not (failed.game_dir / "game.jsonl").exists()
    assert not (failed.game_dir / "game_events.jsonl").exists()
    assert successful.winner == late.winner == "Bravo"
    assert successful.config.config_file == cpu
    assert (late.game_dir / "Alpha_llm_trace.jsonl").read_text().strip() == '{"type":"final_response"}'
    assert '"player":"Alpha"' in (late.game_dir / "game.jsonl").read_text()
    assert json.loads((late.game_dir / "game_meta.json").read_text())["players"][0]["type"] == "replay"
    assert "private-seat" not in (late.game_dir / "manifest.json").read_text()
    commands = capsys.readouterr().out.splitlines()
    assert sorted(commands) == [f"Watch game: uv run mage-watch /service {s.game_dir.name}" for s in result.sessions]


def test_failed_launch_is_counted_alongside_completed_game(tmp_path, controller, monkeypatch, caplog):
    config = Config(config_file=_config(tmp_path, "cpu"), num_games=2, log_dir=tmp_path, skip_compile=True)

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            directory = Path(json["gameDir"])
            if directory.name.endswith("_g1"):
                return httpx2.Response(400, text="bad deck")
            return _started(directory)
        directory = tmp_path / url.split("/games/")[1].split("/")[0]
        _close_logs(directory)
        return httpx2.Response(200, json={"status": "completed", "winner": "Bravo"})

    monkeypatch.setattr(httpx2, "request", http)
    result = orchestrator.run_orchestrator(config, ROOT)
    controller.assert_called_once()
    assert result.exit_code == 1
    assert (result.requested, result.launched, result.completed) == (2, 1, 1)
    assert "bad deck" in result.failures[0]
    assert "Costs unavailable for 1 unfinalized game" in caplog.text
    assert set(result.game_costs) == {1}
    assert result.game_costs[1].reported_usd == {}
    assert result.game_costs[1].unpriced_players == ()
    assert result.blunder_costs == {1: 0.0}
    assert result.sessions[0].game_id is None
    assert result.sessions[1].completed
    assert (tmp_path / "last-cpu").resolve() == result.sessions[1].game_dir


@pytest.mark.parametrize(
    ("stage", "error"),
    [
        ("service", "lost table"),
        ("read", "Alpha_errors.log"),
        ("write", "errors.log"),
        ("merge", "failed merge"),
        ("summary", "cost_usd"),
        ("export", "bad export"),
    ],
)
def test_nonzero_on_service_or_post_game_failure(stage, error, tmp_path, controller, monkeypatch):
    config = Config(config_file=_config(tmp_path, "duel", export=True), log_dir=tmp_path, skip_compile=True)

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            return _started(Path(json["gameDir"]))
        if stage == "service":
            return httpx2.Response(200, json={"status": "failed", "error": "lost table"})
        directory = tmp_path / url.split("/games/")[1].split("/")[0]
        _close_logs(directory)
        if stage == "read":
            (directory / "Alpha_errors.log").write_text("player failure")
        if stage == "summary":
            (directory / "Alpha_cost.json").write_text("{}")
        return httpx2.Response(200, json={"status": "completed", "winner": "Bravo"})

    monkeypatch.setattr(httpx2, "request", http)
    export = Mock(side_effect=GameExportError("bad export"))
    monkeypatch.setattr(batch_coordination, "export_and_analyze", export)
    if stage in ("read", "write"):
        original_open = Path.open

        def checked_open(path, *args, **kwargs):
            if path.name == error:
                raise PermissionError(f"Permission denied: {path}")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", checked_open)
    if stage == "merge":
        monkeypatch.setattr(batch_coordination, "merge_game_log", Mock(side_effect=OSError("failed merge")))
    result = orchestrator.run_orchestrator(config, ROOT)
    controller.assert_called_once()
    assert result.exit_code == 1
    assert (result.requested, result.launched, result.completed) == (1, 1, 0)
    assert error in result.failures[0]
    if stage == "export":
        export.assert_called_once()
    else:
        export.assert_not_called()


def test_emitting_without_annotation_updates_website_and_reports_failure(tmp_path, controller, monkeypatch):
    config = Config(config_file=_config(tmp_path, "duel", export=True), log_dir=tmp_path, skip_compile=True)

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            return _started(Path(json["gameDir"]))
        directory = tmp_path / url.split("/games/")[1].split("/")[0]
        _close_logs(directory)
        return httpx2.Response(200, json={"status": "completed", "winner": "Bravo"})

    def export(game_dir, _root, *, deferred_failures):
        path = tmp_path / f"{game_dir.name}.json"
        path.write_text("{}")
        deferred_failures.append(post_game_analysis.AnnotationFailure(path, "analysis failed", game_dir.name, None))
        return 0.0

    monkeypatch.setattr(httpx2, "request", http)
    monkeypatch.setattr(batch_coordination, "export_and_analyze", export)
    monkeypatch.setattr("builtins.input", lambda _: "emit")
    result = orchestrator.run_orchestrator(config, ROOT)
    controller.assert_called_once()
    assert result.exit_code == 1
    assert result.failures == {0: "Blunder analysis failed: analysis failed"}
    assert (tmp_path / f"{result.sessions[0].game_dir.name}.json").exists()
    orchestrator.generate_all_website_data.assert_called_once_with()


@pytest.mark.parametrize(
    ("player", "module"),
    [
        (PilotPlayer("Alpha", deck="deck.dck", model="test", system_prompt="system"), "pilot"),
        (ReplayPlayer("Alpha", script="moves.json"), "replay"),
        (SleepwalkerPlayer("Alpha"), "sleepwalker"),
    ],
)
def test_player_launcher_never_starts_a_bridge_or_exposes_url_in_argv(player, module, tmp_path, monkeypatch):
    launch = Mock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    seat = Seat("Alpha", "seat_1_0", "private-endpoint")
    monkeypatch.setattr(game_processes.RunningPlayer, "close", Mock())
    with game_processes.start_player(player, seat, ROOT, tmp_path):
        args = launch.call_args.args[0]
    assert args[:3] == [sys.executable, "-m", f"magebench.pilot.{module}"]
    assert not {"private-endpoint", "--server", "--port", "--project-root"}.intersection(args)
    assert launch.call_args.kwargs["env"][SEAT_ENDPOINT] == seat.endpoint


def test_missing_clock_fails_before_service_start(tmp_path, controller):
    path = _config(tmp_path, "missing-clock")
    spec = json.loads(path.read_text())
    del spec["matchTimeLimit"]
    path.write_text(json.dumps(spec))
    result = orchestrator.run_orchestrator(Config(config_file=path, log_dir=tmp_path), ROOT)
    assert result.exit_code == 2
    assert "matchTimeLimit" in result.failures[0]
    controller.assert_not_called()


def test_setup_errors_report_every_game_without_starting_java(tmp_path, controller):
    missing = tmp_path / "missing.json"
    broken = _config(tmp_path, "bad")
    spec = json.loads(broken.read_text())
    spec["players"][0]["type"] = "invalid"
    del spec["players"][0]["ai"]
    broken.write_text(json.dumps(spec))
    config = Config(config_file=missing, batch_config_files=[missing, broken], num_games=2, log_dir=tmp_path)
    result = orchestrator.run_orchestrator(config, ROOT)
    assert result.exit_code == 2
    assert (result.requested, result.launched, result.completed) == (2, 0, 0)
    assert "missing.json" in result.failures[0]
    assert "invalid" in result.failures[1]
    controller.assert_not_called()


def test_wrong_server_engine_never_scores_or_exports(tmp_path, controller, monkeypatch):
    config = Config(config_file=_config(tmp_path, "cpu", export=True), log_dir=tmp_path, skip_compile=True)

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            assert [p["ai"] for p in json["players"]] == ["COMPUTER_MAD", "COMPUTER_MONTE_CARLO"]
            return _started(Path(json["gameDir"]))
        directory = tmp_path / url.split("/games/")[1].split("/")[0]
        _close_logs(directory)
        log = directory / "server_game_events.jsonl"
        log.write_text(log.read_text().replace("ComputerPlayerMCTS", "ComputerPlayerControllableProxy"))
        return httpx2.Response(200, json={"status": "completed", "winner": "Bravo"})

    monkeypatch.setattr(httpx2, "request", http)
    export = Mock()
    monkeypatch.setattr(batch_coordination, "export_and_analyze", export)
    result = orchestrator.run_orchestrator(config, ROOT)
    assert result.exit_code == 1
    controller.assert_called_once()
    assert controller.call_args.kwargs["agents_per_table"] == 0
    assert "expected CPU engines" in result.failures[0]
    assert result.sessions[0].winner is None
    assert not result.sessions[0].completed
    export.assert_not_called()


def test_conflicting_service_result_never_scores_or_exports(tmp_path, controller, monkeypatch):
    config = Config(config_file=_config(tmp_path, "cpu", export=True), log_dir=tmp_path, skip_compile=True)

    def http(method, url, *, json, **_kwargs):
        if method == "POST":
            return _started(Path(json["gameDir"]))
        _close_logs(tmp_path / url.split("/games/")[1].split("/")[0])
        return httpx2.Response(200, json={"status": "completed", "winner": "Alpha"})

    monkeypatch.setattr(httpx2, "request", http)
    export = Mock()
    monkeypatch.setattr(batch_coordination, "export_and_analyze", export)
    result = orchestrator.run_orchestrator(config, ROOT)
    assert result.exit_code == 1
    controller.assert_called_once()
    assert "Invalid winner" in result.failures[0]
    assert result.sessions[0].winner is None
    export.assert_not_called()


@pytest.mark.parametrize(("tournament_id", "retained"), [("season-3", True), (None, False)])
def test_skipping_failed_analysis_never_removes_bracket_replay(tmp_path, monkeypatch, tournament_id, retained):
    def export(game_dir, directory, *, tournament_id):
        path = directory / f"{game_dir.name}.json5"
        path.write_text(json.dumps({"tournament": tournament_id}))
        return path

    def no_input(_prompt):
        raise EOFError

    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setattr(post_game_analysis, "_export_game", export)
    monkeypatch.setattr(post_game_analysis, "_attempt_annotation", Mock(return_value=("bad annotation", 0.0)))
    monkeypatch.setattr("builtins.input", no_input)
    failures = []
    post_game_analysis.export_and_analyze(
        tmp_path / "game_1", tmp_path, deferred_failures=failures, tournament_id=tournament_id
    )
    assert post_game_analysis.resolve_annotation_failures(failures) == {
        "game_1": "Blunder analysis failed: bad annotation"
    }
    assert (tmp_path / "website/public/games/game_1.json5").exists() == retained


def test_client_connection_failure_before_first_table_fails_the_batch(tmp_path, controller, monkeypatch):
    controller.side_effect = RuntimeError("Observer connection failed during startup. See service.log")
    play = Mock()
    monkeypatch.setattr(orchestrator, "play_games", play)
    config = Config(config_file=_config(tmp_path, "cpu"), num_games=2, log_dir=tmp_path, skip_compile=True)
    result = orchestrator.run_orchestrator(config, ROOT)
    assert result.exit_code == 1
    assert result.launched == result.completed == 0
    assert set(result.failures) == {0, 1}
    assert all("Observer connection failed" in error and "service.log" in error for error in result.failures.values())
    play.assert_not_called()
    orchestrator.generate_all_website_data.assert_not_called()
