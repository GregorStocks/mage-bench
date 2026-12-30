"""Scripted seat client. Its external mode runs outside the checkout with only the standard library."""

import json
import os
import signal
import sys
from urllib.request import Request, urlopen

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


def external(mode):
    assert "OPENROUTER_API_KEY" not in os.environ
    assert os.environ["MAGEBENCH_GAME_OBJECTIVE"] == "Win as " + os.environ["MAGEBENCH_PLAYER_NAME"]
    rpc("initialize", {})
    tools = {tool["name"] for tool in rpc("tools/list", {})["tools"]}
    assert tools == set(json.loads(os.environ["MAGEBENCH_GAME_TOOLS"]))
    if mode in {"exit", "stall"}:
        assert call("pass_priority", {})["action_pending"]
        if mode == "stall":
            signal.pause()
    elif mode == "bolt":
        data = call("pass_priority", {})
        for i, step in enumerate(MOVES):
            arguments = dict(step["arguments"])
            if step["name"] == "pass_priority":
                arguments["board_cursor"] = data["board_cursor"]
            data = call(step["name"], arguments, reset_card_references=i == 0)
        assert data["game_over"]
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
