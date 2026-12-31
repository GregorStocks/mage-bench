"""Scripted CLI running in the Docker seat with only the standard library."""

import json
import os
import signal
import sys
from datetime import UTC, datetime
from urllib.request import Request, urlopen

IMAGE = "python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7"

# Same T1 lethal line in both harnesses. The pilot prefetches the opening prompt.
MOVES = [
    {"name": "get_action_choices", "arguments": {}},
    {"name": "choose_action", "arguments": {"choice": "0"}},
    {"name": "pass_priority", "arguments": {}},
    # Two identical failed calls answer the same mulligan before the successful retry.
    {"name": "choose_action", "arguments": {"choice": "9"}},
    {"name": "choose_action", "arguments": {"choice": "9"}},
    {"name": "choose_action", "arguments": {"choice": "no"}},
    {"name": "pass_priority", "arguments": {}},
    {"name": "choose_action", "arguments": {"choice": "p14"}},
    {"name": "pass_priority", "arguments": {}},
    {"name": "choose_action", "arguments": {"choice": "p11"}},
    {"name": "choose_action", "arguments": {"choice": "1"}},
    {"name": "pass_priority", "arguments": {"until": "my_turn"}},
]


def rpc(method, params):
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = Request(os.environ["MAGEBENCH_SEAT_ENDPOINT"], data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)["result"]


def call(name, arguments, **meta):
    result = rpc("tools/call", {"name": name, "arguments": arguments, "_meta": meta})
    data = result["structuredContent"]
    print(
        json.dumps({"tool": name, "arguments": arguments, "data": data, "text": result["content"][0]["text"]}),
        flush=True,
    )
    if arguments == {"choice": "9"}:
        assert data["success"] is False and data["error"], data
    else:
        assert "error" not in data, data
    return data


def play_bolt():
    """A trusted adapter with two game calls in a response and an agent restart."""
    data = call("pass_priority", {})
    sequence = 0
    session = "private-session"

    def emit(kind, turn, public, ids):
        nonlocal sequence
        sequence += 1
        row = {
            "ts": datetime.now(UTC).isoformat(),
            "type": kind,
            "session_id": session,
            "turn_id": f"private-turn-{turn}",
            "model_call_ids": ids,
            "public": public,
            "native": {"command": "private-command", "headers": {"Authorization": "private-auth"}},
        }
        print(json.dumps(row), file=trace, flush=True)
        return sequence

    with os.fdopen(int(os.environ["MAGEBENCH_TRACE_FD"]), "w") as trace:
        for i, step in enumerate(MOVES):
            if i == 0:
                emit("shell", 1, {"latency_ms": 7}, [])
                response = emit(
                    "llm_response",
                    1,
                    {"reasoning_summary": "Choose to play first.", "usage": {"completion_tokens": 12}},
                    ["read", "move"],
                )
            if i == 3:
                emit("subagent", i, {}, [])
                emit("compaction", i, {}, [])
                session = "restarted-session"
                emit("restart", i, {}, [])
            if i > 1:
                response = emit("llm_response", i, {"assistant_text": "Keep."} if i == 5 else {}, ["move"])
            arguments = dict(step["arguments"])
            if step["name"] == "pass_priority":
                arguments["board_cursor"] = data["board_cursor"]
            data = call(
                step["name"],
                arguments,
                reset_card_references=i == 0,
                response_seq=response,
                model_call_id="read" if i == 0 else "move",
            )
    assert data["game_over"]


def external(mode):
    assert "OPENROUTER_API_KEY" not in os.environ
    assert os.environ["MAGEBENCH_GAME_OBJECTIVE"] == "Win as " + os.environ["MAGEBENCH_PLAYER_NAME"]
    rpc("initialize", {})
    tools = {tool["name"] for tool in rpc("tools/list", {})["tools"]}
    assert tools == set(json.loads(os.environ["MAGEBENCH_GAME_TOOLS"]))
    if mode in {"exit", "stall", "bad-trace"}:
        assert call("pass_priority", {})["action_pending"]
        if mode == "stall":
            signal.pause()
        if mode == "bad-trace":
            os.write(int(os.environ["MAGEBENCH_TRACE_FD"]), b"\xff\n")
    elif mode == "bolt":
        play_bolt()
    else:
        assert mode == "pass"
        while True:
            data = call("pass_priority", {"until": "end_of_turn"})
            if data.get("game_over"):
                assert data["player_dead"]
                return
            if data["stop_reason"] == "non_priority_action":
                call("choose_action", {"choice": "no"})


if __name__ == "__main__":
    external(sys.argv[1])
