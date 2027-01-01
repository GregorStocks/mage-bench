"""A pinned Codex CLI plays a real Java game with a loopback Responses API."""

import json
import subprocess
import sys
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from magebench.cli.analysis.codex_decision import analyze
from magebench.game.export_game import build_export
from magebench.game.game_export_types import game_export_to_jsonable
from magebench.orchestration.config import Config
from magebench.orchestration.game_processes import PythonRunner
from magebench.orchestration.orchestrator import run_orchestrator
from magebench.pilot import codex as cli
from magebench.pilot.codex import CODEX_VERSION
from tests.fixtures.jumpstart import check_recorded_calls, jumpstart_move
from tests.golden_helpers import REPO_ROOT, assert_golden_export, assert_observer_log, extract_blunder_decisions
from tests.golden_test_identities import golden_test

VERDICT = {
    "severity": "minor",
    "description": "Skipped a free attack.",
    "action_taken": "Passed.",
    "better_line": "Attack for two.",
}


class Responses(BaseHTTPRequestHandler):
    def send_event(self, event, **fields):
        data = json.dumps({"type": event, **fields})
        self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode())

    def do_POST(self):
        assert self.path == "/v1/responses"
        assert self.headers["Authorization"] == "Bearer offline-only"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        seq = len(self.server.requests)
        assert seq < 100
        turn = body["input"][-1]
        prompt = "" if seq == 1 else turn["output"]
        if isinstance(prompt, list):
            timing, content = prompt
            assert timing["text"].startswith("Wall time:")
            assert content["type"] == "input_text"
            prompt = content["text"]
        if "text" in body and "format" in body["text"]:
            assert body["text"]["format"]["type"] == "json_schema"
            assert not any(t["name"].startswith("mcp__") for t in body["tools"])
            items = [
                {
                    "type": "message",
                    "id": "msg_verdict",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps({"annotation": VERDICT})}],
                }
            ]
        elif '"game_over":true' in prompt:
            items = [
                {
                    "type": "message",
                    "id": "msg_end",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Done."}],
                }
            ]
        else:
            tool, args = jumpstart_move(seq, prompt, "Codex")
            items = [
                {"id": f"rs_{seq}", "type": "reasoning", "summary": [{"type": "summary_text", "text": f"Plan {seq}"}]},
                {
                    "id": f"fc_{seq}",
                    "type": "function_call",
                    "namespace": "mcp__game",
                    "name": tool,
                    "call_id": f"call_{seq}",
                    "arguments": json.dumps(args),
                },
            ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.send_event("response.created", response={"id": f"resp_{seq}"})
        for index, item in enumerate(items):
            if item["type"] == "reasoning" and seq in (1, 2):
                # First summary is stream-only. The second is also in the completed
                # item. Both must reach the standard replay exactly once.
                self.send_event("response.output_item.added", item={**item, "summary": []}, output_index=index)
                part = {"item_id": item["id"], "output_index": index, "summary_index": 0}
                self.send_event(
                    "response.reasoning_summary_part.added", **part, part={"type": "summary_text", "text": ""}
                )
                for text in ("Plan ", str(seq)):
                    self.send_event("response.reasoning_summary_text.delta", **part, delta=text)
                self.send_event("response.reasoning_summary_text.done", **part, text=f"Plan {seq}")
                self.send_event("response.reasoning_summary_part.done", **part, part=item["summary"][0])
                if seq == 1:
                    item["summary"] = []
            else:
                self.send_event("response.output_item.added", item=item, output_index=index)
            self.send_event("response.output_item.done", item=item, output_index=index)
        self.send_event(
            "response.completed",
            response={
                "id": f"resp_{seq}",
                "status": "completed",
                "output": items,
                "usage": {
                    "input_tokens": 65,
                    "input_tokens_details": {"cached_tokens": 3},
                    "output_tokens": 20,
                    "output_tokens_details": {"reasoning_tokens": 4},
                    "total_tokens": 85,
                },
            },
        )


class ClosingSeat(Responses):
    """Let the CLI discover pass_priority, then close the seat on the first move."""

    def do_POST(self):
        if self.path == "/v1/responses":
            super().do_POST()
            return
        assert self.path == "/mcp/test"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = request["method"]
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "tools/call":
            self.server.moves.append(request["params"]["name"])
            self.send_response(self.server.status)
            self.end_headers()
            return
        result = {
            "initialize": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "game", "version": "1"},
            },
            "tools/list": {
                "tools": [{"name": "pass_priority", "description": "Pass", "inputSchema": {"type": "object"}}]
            },
        }[method]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode())


@golden_test("codex_seat_revocation")
def test_codex_seat_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-only")
    with ThreadingHTTPServer(("127.0.0.1", 0), ClosingSeat) as server:
        monkeypatch.setenv("TEST_RESPONSES_PORT", str(server.server_port))
        monkeypatch.setenv("MAGEBENCH_SEAT_ENDPOINT", f"http://127.0.0.1:{server.server_port}/mcp/test")
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            for status in (410, 500):
                server.requests, server.moves, server.status = [], [], status
                directory = tmp_path / str(status)
                directory.mkdir()
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "tests.fixtures.codex_player",
                        "--username",
                        "Codex",
                        "--game-dir",
                        str(directory),
                        "--route",
                        "openrouter",
                        "--model",
                        "openai/gpt-5.5",
                        "--effort",
                        "medium",
                        "--objective",
                        "Pass priority.",
                        "--tools",
                        "pass_priority",
                        "choose_action",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert server.moves == ["pass_priority"] and len(server.requests) == 1, result.stderr
                if status == 410:
                    assert result.returncode == 0, result.stderr
                else:
                    assert result.returncode != 0 and "HTTP 500" in result.stderr
                events = (directory / "Codex_llm.jsonl").read_text().splitlines()
                assert [json.loads(line)["type"] for line in events] == ["llm_response"]
        finally:
            server.shutdown()
            thread.join()


@golden_test("codex_jumpstart")
def test_codex_jumpstart(game_service, tmp_path, monkeypatch):
    source = json.loads((REPO_ROOT / "configs/jumpstart-codex.json").read_text())
    codex, _ = source["players"]
    codex["route"] = "openrouter"
    codex["model"] = "openai/gpt-5.5"
    codex["reasoningEffort"] = "medium"
    deck = "tests/decks/goblins_lightning.dck"
    codex["deck"] = deck
    source["players"][1] = {"type": "pilot", "name": "Pilot", "preset": "gpt54n-low", "deck": deck}
    source["skipInitShuffling"] = True
    path = tmp_path / "match.json"
    path.write_text(json.dumps(source))
    game_request = Config.game_request

    def ordered(config, root, directory):
        return {**game_request(config, root, directory), "choosingPlayer": "Codex", "timeoutSeconds": 180}

    monkeypatch.setattr(Config, "game_request", ordered)
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-only")
    prepare = PythonRunner.prepare
    requests = []

    def offline(runner, assignment):
        command = prepare(runner, assignment)
        module = {"pilot": "pi_opponent", "codex": "codex_player"}[runner.module]
        return replace(command, argv=[sys.executable, "-m", f"tests.fixtures.{module}", *command.argv[3:]])

    monkeypatch.setattr(PythonRunner, "prepare", offline)
    with ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
        server.requests = requests
        monkeypatch.setenv("TEST_RESPONSES_PORT", str(server.server_port))
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            monkeypatch.setattr(cli, "llm_base_url", lambda _provider: f"http://127.0.0.1:{server.server_port}/v1")
            route = cli.CodexRoute("openrouter", "openai/gpt-5.5", "medium")
            assert analyze(route, "No opposing creatures. I passed with an untapped 2/2.") == VERDICT
            assert len(requests) == 1
            requests.clear()
            result = run_orchestrator(
                Config(config_file=path, log_dir=tmp_path / "games"), REPO_ROOT, service=game_service
            )
        finally:
            server.shutdown()
            thread.join()
    assert result.exit_code == 0, result.failures
    (session,) = result.sessions
    directory = session.game_dir
    assert_observer_log(directory)
    replay = build_export(directory)
    assert replay.winner == "Codex" and not replay.errors
    check_recorded_calls(replay, directory, 0)
    calls = check_recorded_calls(replay, directory, 1)
    assert len(requests) == len(calls) + 1
    assert len(extract_blunder_decisions(replay, directory)) == len(replay.decisions) > 20
    pilot, player = replay.players
    assert pilot.harness.name == "pilot"
    assert player.name == "Codex" and player.harness.name == "codex" and player.harness.version == CODEX_VERSION
    assert player.inference.billing == "api" and player.inference.provider == "openrouter"
    assert player.model == "openai/gpt-5.5" and player.reasoning_effort == "medium"
    assert all(p.tool_calls_failed == 0 for p in replay.players)
    for request in requests:
        assert request["model"] == player.model and request["reasoning"]["effort"] == player.reasoning_effort
        tools = {t["name"]: t for t in request["tools"]}
        assert not {"exec_command", "shell", "apply_patch", "view_image", "tool_search"} & tools.keys()
        assert {t["name"] for t in tools["mcp__game"]["tools"]} == set(player.tools)
    for body, call in zip(requests[1:], calls, strict=True):
        if call["result"].get("action_pending"):
            assert body["input"][-1]["output"][1]["text"] == call["text"]
    events = [e for e in replay.llm_events if e.player == player.name and e.type == "llm_response"]
    assert len(events) == len(requests)
    issued = [e for e in replay.llm_events if e.player == player.name and e.type == "tool_call"]
    assert [e.response_seq for e in issued] == [e.seq for e in events[:-1]]
    assert [c["model_call_id"] for c in calls] == [f"call_{i + 1}" for i in range(len(calls))]
    assert [e.reasoning_summary for e in events[:-1]] == [f"Plan {i + 1}" for i in range(len(calls))]
    (rollout,) = (directory / "Codex_sessions").rglob("rollout-*.jsonl")
    records = [json.loads(line) for line in rollout.read_text().splitlines()]
    summaries = [
        r["payload"]["summary"] for r in records if r["type"] == "response_item" and r["payload"]["type"] == "reasoning"
    ]
    assert summaries[:2] == [[], [{"type": "summary_text", "text": "Plan 2"}]]
    assert sum(e.usage.reasoning_tokens for e in events if e.usage) == 4 * len(requests)
    assert sum(e.usage.prompt_tokens for e in events if e.usage) == 65 * len(requests)
    assert "offline-only" not in json.dumps(game_export_to_jsonable(replay))
    assert_golden_export("codex_jumpstart", replace(replay, id="codex_jumpstart"))
