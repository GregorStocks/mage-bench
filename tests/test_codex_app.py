"""The app-server wire format differs from the JSONL emitted by exec."""

import io
import json

import pytest

from magebench.pilot.codex_app import play, turn_events


def event(method, **params):
    return {"method": method, "params": {"threadId": "game", "turnId": "t", **params}}


def chunk(item, index, delta):
    return event("item/reasoning/summaryTextDelta", itemId=item, summaryIndex=index, delta=delta)


def summary(item, *parts):
    return event(
        "item/completed", item={"type": "reasoning", "id": item, "summary": list(parts), "content": ["PRIVATE"]}
    )


def usage(n):
    return event(
        "thread/tokenUsage/updated",
        tokenUsage={
            "total": {"inputTokens": n * 10, "cachedInputTokens": n, "outputTokens": 2 * n, "reasoningOutputTokens": n}
        },
    )


FINISH = event("turn/completed", turn={"id": "t", "status": "completed"})


def test_public_summary_parts_merged_by_item_and_index():
    events = [
        chunk("a", 0, "Ch"),
        chunk("b", 0, "Other item"),
        chunk("a", 0, "oose"),
        chunk("a", 1, "Stream only"),
        event("item/reasoning/textDelta", itemId="a", delta="PRIVATE"),
        summary("a", "Choose"),
        usage(1),
        summary("b"),
        summary("c", "Completed only"),
        summary("d"),
        event("item/completed", item={"type": "agentMessage", "text": "Done."}),
        usage(2),
        FINISH,
    ]
    emitted = list(turn_events(iter(events), "game", "t"))
    assert "PRIVATE" not in json.dumps(emitted)
    items = [e["item"] for e in emitted if e["type"] == "item.completed"]
    assert [i["text"] for i in items] == ["Choose\nStream only", "Other item", "Completed only", "", "Done."]
    assert items[0]["streamed_summary"] == ["Choose", "Stream only"]
    assert items[0]["completed_summary"] == ["Choose"]
    assert [e["usage"]["reasoning_output_tokens"] for e in emitted if "usage" in e] == [2]


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_app_session_settings_and_tool_result(provider, tmp_path):
    tool = {
        "type": "mcpToolCall",
        "server": "game",
        "id": "call",
        "tool": "pass_priority",
        "arguments": {},
        "status": "inProgress",
        "error": None,
        "result": None,
    }
    events = [
        {"id": 1, "result": {}},
        {"id": 2, "result": {"thread": {"id": "game"}, "model": "model", "modelProvider": provider}},
        {"id": 3, "result": {"turn": {"id": "t"}}},
        event("item/started", item=tool),
        event(
            "item/completed",
            item={**tool, "status": "completed", "result": {"content": [], "structuredContent": {"game_over": True}}},
        ),
        usage(1),
        FINISH,
    ]
    stdin = io.StringIO()
    output = list(play(stdin, map(json.dumps, events), tmp_path, "Play", "model", "high", provider))
    init, ready, thread, turn = map(json.loads, stdin.getvalue().splitlines())
    assert init["method"] == "initialize" and ready["method"] == "initialized"
    assert thread["params"]["sandbox"] == "read-only" and thread["params"]["ephemeral"] is False
    assert thread["params"]["approvalPolicy"] == "never"
    assert turn["params"]["summary"] == ("detailed" if provider == "openai" else "auto")
    assert turn["params"]["effort"] == "high"
    assert output[2]["item"]["type"] == "mcp_tool_call"
    assert output[3]["item"]["result"]["structured_content"] == {"game_over": True}


@pytest.mark.parametrize(
    ("events", "error"),
    [
        ([event("item/started", item={"type": "commandExecution"})], "Unexpected Codex item"),
        ([event("model/rerouted")], "changed models"),
        ([event("item/completed", threadId="other")], "Unexpected Codex thread"),
        ([event("item/completed", turnId="other")], "Unexpected Codex turn"),
        ([FINISH], "Incomplete"),
        ([chunk("a", 0, "unfinished"), usage(1), FINISH], "Incomplete"),
        ([usage(1)], "exited"),
    ],
)
def test_unexpected_protocol_events_fail_closed(events, error):
    with pytest.raises((RuntimeError, ValueError), match=error):
        list(turn_events(iter(events), "game", "t"))


def test_reject_unexpected_server_request(tmp_path):
    lines = iter([json.dumps({"method": "approval", "id": 1, "params": {"secret": "PRIVATE"}})])
    with pytest.raises(RuntimeError, match="Unexpected Codex approval") as exc:
        list(play(io.StringIO(), lines, tmp_path, "Play", "model", "medium", "openai"))
    assert "PRIVATE" not in str(exc.value)
