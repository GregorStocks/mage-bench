"""Tests for the blunder audit web UI server."""

import gzip
import json
import threading
import time
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest

import magebench.analysis.blunder.blunder_audit_web as blunder_audit_web
import magebench.analysis.blunder.blunder_eval_common as blunder_eval_common
from magebench.common.json5_utils import dumps_json5

VALID_GAME_ID = "game_20260214_005111_g1"


@pytest.fixture
def _temp_ground_truth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up temp ground truth directory with sample data."""
    gt_dir = tmp_path / "ground_truth"
    gt_dir.mkdir()
    monkeypatch.setattr("magebench.analysis.blunder.blunder_eval_common.GROUND_TRUTH_DIR", gt_dir)

    # Write a sample ground truth file
    data = [
        {"decision_index": 0},
        {"decision_index": 5, "verdict": "blunder", "human_notes": "obvious"},
    ]
    (gt_dir / f"{VALID_GAME_ID}.json").write_text(json.dumps(data))
    return gt_dir


@pytest.fixture
def _temp_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up temp config with custom hostname."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"hostname": "my-server.local"}))
    monkeypatch.setattr("magebench.analysis.blunder.blunder_audit_web.CONFIG_PATH", config_path)
    return config_path


@pytest.fixture
def server_port(_temp_ground_truth: Path) -> int:
    """Start the audit web server on a free port and return the port."""
    blunder_audit_web._load_game_cached.cache_clear()
    handler = blunder_audit_web.AuditHandler
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    # Wait for server to be ready
    for _ in range(20):
        try:
            urlopen(f"http://127.0.0.1:{port}/api/stats", timeout=1)
            break
        except URLError:
            time.sleep(0.1)
    yield port
    httpd.shutdown()
    httpd.server_close()
    blunder_audit_web._load_game_cached.cache_clear()


def _get(port: int, path: str) -> dict:
    """Make a GET request and return parsed JSON."""
    resp = urlopen(f"http://127.0.0.1:{port}{path}", timeout=5)
    return json.loads(resp.read())


class TestStatsEndpoint:
    def test_returns_counts(self, server_port: int) -> None:
        stats = _get(server_port, "/api/stats")
        assert stats["total"] == 2
        assert stats["audited"] == 1
        assert stats["unaudited"] == 1
        assert stats["verdicts"]["blunder"] == 1

    def test_games_count(self, server_port: int) -> None:
        stats = _get(server_port, "/api/stats")
        assert stats["games"] == 1


class TestPlaysEndpoint:
    def test_lists_all_plays(self, server_port: int) -> None:
        plays = _get(server_port, "/api/plays")
        assert len(plays) == 2
        # Should be sorted newest game first, but we only have one game
        game_ids = {p["game_id"] for p in plays}
        assert game_ids == {VALID_GAME_ID}

    def test_includes_verdict(self, server_port: int) -> None:
        plays = _get(server_port, "/api/plays")
        by_di = {p["decision_index"]: p for p in plays}
        assert by_di[0]["verdict"] is None
        assert by_di[5]["verdict"] == "blunder"


class TestStaticFiles:
    def test_serves_html(self, server_port: int) -> None:
        resp = urlopen(f"http://127.0.0.1:{server_port}/", timeout=5)
        assert resp.status == 200
        content_type = resp.headers.get("Content-Type", "")
        assert "text/html" in content_type

    def test_serves_game_renderer_js(self, server_port: int) -> None:
        resp = urlopen(f"http://127.0.0.1:{server_port}/game-renderer.js", timeout=5)
        assert resp.status == 200
        body = resp.read().decode()
        assert "GameRenderer" in body

    def test_serves_game_renderer_css(self, server_port: int) -> None:
        resp = urlopen(f"http://127.0.0.1:{server_port}/game-renderer.css", timeout=5)
        assert resp.status == 200

    def test_serves_game_viewer_js(self, server_port: int) -> None:
        resp = urlopen(f"http://127.0.0.1:{server_port}/game-viewer.js", timeout=5)
        assert resp.status == 200
        body = resp.read().decode()
        assert "GameViewer" in body
        assert "agent-trace.js" in body
        trace = urlopen(f"http://127.0.0.1:{server_port}/agent-trace.js", timeout=5)
        assert "javascript" in trace.headers["Content-Type"]
        assert "export function agentTraceHtml" in trace.read().decode()

    def test_serves_game_viewer_css(self, server_port: int) -> None:
        resp = urlopen(f"http://127.0.0.1:{server_port}/game-viewer.css", timeout=5)
        assert resp.status == 200


class TestHostnameConfig:
    def test_reads_hostname(self, _temp_config: Path, _temp_ground_truth: Path) -> None:
        assert blunder_audit_web._get_hostname() == "my-server.local"

    def test_defaults_to_localhost(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(blunder_audit_web, "CONFIG_PATH", Path("/nonexistent/config.json"))
        assert blunder_audit_web._get_hostname() == "localhost"


class TestExpectedApiErrors:
    def test_find_decision_raises_audit_api_error(self) -> None:
        with pytest.raises(blunder_audit_web.AuditApiError, match="Decision 9 not found"):
            blunder_audit_web._find_decision([], 9)

    def test_play_detail_returns_json_500(self, server_port: int, monkeypatch: pytest.MonkeyPatch) -> None:
        def _raise(_game_id: str, _di: int) -> dict:
            raise blunder_audit_web.AuditApiError("detail failed")

        monkeypatch.setattr(blunder_audit_web, "_build_play_detail", _raise)

        with pytest.raises(HTTPError) as excinfo:
            urlopen(f"http://127.0.0.1:{server_port}/api/plays/{VALID_GAME_ID}/0", timeout=5)

        assert excinfo.value.code == 500
        assert json.loads(excinfo.value.read()) == {"error": "detail failed"}

    def test_post_invalid_json_returns_400(self, server_port: int) -> None:
        req = Request(
            f"http://127.0.0.1:{server_port}/api/plays/{VALID_GAME_ID}/5/verdict",
            data=b"{",
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with pytest.raises(HTTPError) as excinfo:
            urlopen(req, timeout=5)

        assert excinfo.value.code == 400
        assert json.loads(excinfo.value.read()) == {
            "error": "Invalid JSON: Expecting property name enclosed in double quotes"
        }

    def test_verdict_returns_json_500(self, server_port: int, monkeypatch: pytest.MonkeyPatch) -> None:
        def _raise(_game_id: str, _di: int, _body: dict) -> dict:
            raise blunder_audit_web.AuditApiError("save failed")

        monkeypatch.setattr(blunder_audit_web, "_handle_verdict", _raise)
        req = Request(
            f"http://127.0.0.1:{server_port}/api/plays/{VALID_GAME_ID}/5/verdict",
            data=json.dumps({"verdict": "blunder"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with pytest.raises(HTTPError) as excinfo:
            urlopen(req, timeout=5)

        assert excinfo.value.code == 500
        assert json.loads(excinfo.value.read()) == {"error": "save failed"}


class TestNotFound:
    def test_unknown_path_returns_404(self, server_port: int) -> None:
        req = Request(f"http://127.0.0.1:{server_port}/api/nonexistent")
        with pytest.raises(HTTPError, match="404") as excinfo:
            urlopen(req, timeout=5)
        assert excinfo.value.code == 404


class TestPathValidation:
    def test_rejects_invalid_game_filter(self, server_port: int) -> None:
        with pytest.raises(HTTPError) as excinfo:
            urlopen(
                f"http://127.0.0.1:{server_port}/api/plays?game=../../etc/passwd",
                timeout=5,
            )

        assert excinfo.value.code == 400
        assert json.loads(excinfo.value.read()) == {"error": "Invalid game_id: '../../etc/passwd'"}

    @pytest.mark.parametrize("invalid", [f"{VALID_GAME_ID}/extra", f"{VALID_GAME_ID}.json5", "../secret"])
    def test_rejects_invalid_game_id(self, server_port: int, invalid: str) -> None:
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/games/{invalid}")

        assert excinfo.value.code == 400
        assert json.loads(excinfo.value.read()) == {"error": f"Invalid game_id: '{invalid}'"}


@pytest.fixture
def game_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(blunder_eval_common, "GAMES_DIR", tmp_path)
    return tmp_path / f"{VALID_GAME_ID}.json5"


@pytest.fixture
def replay() -> dict:
    return {
        "version": 9,
        "id": VALID_GAME_ID,
        "timestamp": "2026-02-14T00:51:11Z",
        "game_type": "Two Player Duel",
        "deck_type": "Constructed",
        "total_turns": 1,
        "winner": None,
        "harness_epoch": 46,
        "youtube_url": "",
        "players": [],
        "card_images": {},
        "snapshots": [
            {
                "seq": 1,
                "turn": 1,
                "phase": "MAIN",
                "step": "MAIN",
                "active_player": "Alice",
                "priority_player": "Alice",
                "players": [
                    {
                        "name": "Alice",
                        "life": 20,
                        "library_size": 53,
                        "battlefield": [],
                        "graveyard": [],
                        "hand": [{"name": "Island"}],
                    }
                ],
                "stack": [],
            }
        ],
        "actions": [{"seq": 1, "from": "Alice", "message": "Hello!\nGood luck!"}],
        "llm_events": [
            {"type": "tool_call", "player": "Alice", "tool": "choose_action", "args": {"index": 0}, "result": "ok"}
        ],
        "decisions": [
            {
                "index": 0,
                "snapshot_index": 0,
                "player": "Alice",
                "turn": 1,
                "phase": "MAIN",
                "step": "MAIN",
                "action_type": "GAME_SELECT",
                "response_type": "index",
                "message": "Choose action",
                "choices": [{"name": "Island"}],
                "choice_count": 1,
                "is_forced": False,
                "chosen": 0,
                "llm_event_indices": [0],
                "subsequent_actions": [],
            }
        ],
        "game_over": None,
        "annotations": [],
        "blunder_script_version": 1,
        "season": 1,
        "tournament": None,
    }


class TestGameEndpoint:
    @pytest.mark.parametrize("compressed", [False, True])
    def test_serves_complete_json_and_reuses_export_for_play(
        self,
        server_port: int,
        game_path: Path,
        replay: dict,
        *,
        compressed: bool,
    ) -> None:
        text = dumps_json5(replay)
        if compressed:
            game_path.write_text("obsolete plain file")
            game_path = game_path.with_suffix(".json5.gz")
            game_path.write_bytes(gzip.compress(text.encode()))
        else:
            game_path.write_text(text)

        with patch.object(
            blunder_eval_common, "_read_export_text", wraps=blunder_eval_common._read_export_text
        ) as read:
            with urlopen(f"http://127.0.0.1:{server_port}/api/games/{VALID_GAME_ID}", timeout=5) as response:
                assert response.headers.get_content_type() == "application/json"
                game = json.load(response)
            detail = _get(server_port, f"/api/plays/{VALID_GAME_ID}/0")
            read.assert_called_once_with(game_path)

        assert game == replay
        assert detail["hand"] == "Island"
        assert detail["message"] == game["decisions"][0]["message"]
        assert detail["aftermath_index"] == 0

    @pytest.mark.usefixtures("game_path")
    def test_missing_game_returns_json_404(self, server_port: int) -> None:
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/games/{VALID_GAME_ID}")
        assert excinfo.value.code == 404
        assert json.loads(excinfo.value.read()) == {"error": f"Game file not found for '{VALID_GAME_ID}'"}

    def test_missing_decision_returns_json_404(self, server_port: int, game_path: Path, replay: dict) -> None:
        game_path.write_text(dumps_json5(replay))
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/plays/{VALID_GAME_ID}/5")
        assert excinfo.value.code == 404
        assert "Decision 5 not found" in json.loads(excinfo.value.read())["error"]

    def test_mismatched_game_id_fails(self, server_port: int, game_path: Path, replay: dict) -> None:
        replay["id"] = "game_20260214_005112"
        game_path.write_text(dumps_json5(replay))
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/games/{VALID_GAME_ID}")
        assert excinfo.value.code == 500
        assert json.loads(excinfo.value.read()) == {"error": f"Expected game {VALID_GAME_ID}, got game_20260214_005112"}

    @pytest.mark.parametrize(("suffix", "content"), [(".json5", b"{"), (".json5.gz", gzip.compress(b"{}")[:-2])])
    def test_truncated_export_returns_json_error(
        self,
        server_port: int,
        game_path: Path,
        suffix: str,
        content: bytes,
    ) -> None:
        game_path.with_suffix(suffix).write_bytes(content)
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/games/{VALID_GAME_ID}")
        assert excinfo.value.code == 500
        assert VALID_GAME_ID in json.loads(excinfo.value.read())["error"]

    def test_invalid_export_is_not_cached(self, server_port: int, game_path: Path, replay: dict) -> None:
        game_path.write_text("{}")
        with pytest.raises(HTTPError) as excinfo:
            _get(server_port, f"/api/games/{VALID_GAME_ID}")
        assert excinfo.value.code == 500
        assert "version must be an int" in json.loads(excinfo.value.read())["error"]
        game_path.write_text(dumps_json5(replay))
        assert _get(server_port, f"/api/games/{VALID_GAME_ID}")["id"] == VALID_GAME_ID


class TestServerBinding:
    def test_main_defaults_to_explicit_all_interfaces_binding(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        captured: dict[str, object] = {}

        class FakeServer:
            def __init__(self, address: tuple[str, int], _handler: type) -> None:
                captured["address"] = address

            def serve_forever(self) -> None:
                raise KeyboardInterrupt

            def shutdown(self) -> None:
                captured["shutdown"] = True

        monkeypatch.setattr(blunder_audit_web, "HTTPServer", FakeServer)
        monkeypatch.setattr(blunder_audit_web, "_find_free_port", lambda: 4567)
        monkeypatch.setattr(blunder_audit_web, "_get_hostname", lambda: "devbox")
        monkeypatch.setattr(blunder_audit_web, "load_ground_truth", dict)
        monkeypatch.setattr("sys.argv", ["blunder_audit_web.py"])

        blunder_audit_web.main()

        output = capsys.readouterr().out
        assert captured["address"] == (blunder_audit_web.DEFAULT_BIND_HOST, 4567)
        assert captured["shutdown"] is True
        assert "Listening on 0.0.0.0:4567" in output
        assert "Blunder audit UI: http://devbox:4567/" in output

    def test_main_allows_bind_host_override(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        captured: dict[str, object] = {}

        class FakeServer:
            def __init__(self, address: tuple[str, int], _handler: type) -> None:
                captured["address"] = address

            def serve_forever(self) -> None:
                raise KeyboardInterrupt

            def shutdown(self) -> None:
                captured["shutdown"] = True

        monkeypatch.setattr(blunder_audit_web, "HTTPServer", FakeServer)
        monkeypatch.setattr(blunder_audit_web, "_find_free_port", lambda: 4567)
        monkeypatch.setattr(blunder_audit_web, "_get_hostname", lambda: "devbox")
        monkeypatch.setattr(blunder_audit_web, "load_ground_truth", dict)
        monkeypatch.setattr(
            "sys.argv",
            ["blunder_audit_web.py", "--bind-host", "127.0.0.1"],
        )

        blunder_audit_web.main()

        output = capsys.readouterr().out
        assert captured["address"] == ("127.0.0.1", 4567)
        assert captured["shutdown"] is True
        assert "Listening on 127.0.0.1:4567" in output
        assert "Blunder audit UI: http://127.0.0.1:4567/" in output
