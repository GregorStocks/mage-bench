"""Shared scripted moves and checks for external Jumpstart seats."""

import json
import re


def jumpstart_move(number, prompt, actor):
    if number == 1:
        return "pass_priority", {}
    if "Select a starting player" in prompt:
        return "choose_action", {"choice": re.search(rf"{re.escape(actor)} \[id=(p\d+)\]", prompt)[1]}
    if "Message: Mulligan" in prompt:
        return "choose_action", {"choice": "no"}
    if "Message: Select attackers" in prompt:
        return "choose_action", {"attackers": "all"}
    for name in ("Mountain", "Lightning Elemental", "Boggart Brute", "Goblin Instigator", "Goblin Arsonist"):
        card = re.search(rf"{name} \[id=(p\d+), (land|cast)", prompt)
        if card:
            return "choose_action", {"choice": card[1]}
    return "pass_priority", {}


def check_recorded_calls(replay, game_dir, seat):
    calls = [json.loads(line) for line in (game_dir / f"seat-{seat}-mcp.jsonl").read_text().splitlines()]
    player = replay.players[seat].name
    events = [e for e in replay.llm_events if e.type == "tool_call" and e.player == player]
    assert calls[-1]["result"]["game_over"]
    for call, event in zip(calls, events, strict=True):
        assert call["type"] == "tool_call" and call["player"] == player
        assert (event.mcp_seq, event.game_seq) == (call["seq"], call["game_seq"])
        assert (event.tool, event.args) == (call["tool"], call["arguments"])
        assert json.loads(event.result) == call["result"]
    return calls
