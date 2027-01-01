"""Stream one game through the pinned Codex app server over private stdio."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import IO


def _send(stdin: IO[str], method: str, params: dict, request_id: int | None) -> None:
    message: dict = {"method": method, "params": params}
    if request_id is not None:
        message["id"] = request_id
    print(json.dumps(message), file=stdin, flush=True)


def _messages(lines: Iterator[str]) -> Iterator[dict]:
    for line in lines:
        message = json.loads(line)
        if "id" in message and "method" in message:
            raise RuntimeError("Unexpected Codex approval or tool request")
        if "error" in message:
            raise RuntimeError("Codex rejected an app-server request")
        yield message


def _reply(events: Iterator[dict], request_id: int) -> dict:
    for event in events:
        if "id" in event:
            if event["id"] != request_id:
                raise ValueError("Unexpected Codex RPC response")
            result = event["result"]
            if not isinstance(result, dict):
                raise ValueError("Invalid Codex RPC response")
            return result
        if event["method"] in {"error", "model/rerouted", "turn/completed", "item/started"}:
            raise RuntimeError("Codex failed during startup")
    raise RuntimeError("Codex app server exited during startup")


def _summary(item: dict, chunks: dict[int, list[str]]) -> dict:
    # A completed part may repeat a streamed part or arrive without any deltas.
    # Keep stream-only parts, but never concatenate two copies of the same part.
    parts = {index: "".join(deltas) for index, deltas in chunks.items()}
    streamed = [parts[i] for i in sorted(parts)]
    parts.update({index: text for index, text in enumerate(item["summary"]) if text})
    return {
        "type": "reasoning",
        "id": item["id"],
        "text": "\n".join(parts[i] for i in sorted(parts)),
        "streamed_summary": streamed,
        "completed_summary": item["summary"],
    }


def turn_events(events: Iterator[dict], thread_id: str, turn_id: str) -> Iterator[dict]:
    """Project public fields to the seat event stream. Never copy a reasoning item's content."""
    yield {"type": "thread.started", "thread_id": thread_id}
    yield {"type": "turn.started"}
    streams: dict[str, dict[int, list[str]]] = {}
    total = None
    for event in events:
        method = event["method"]
        params = event["params"]
        if "threadId" in params and params["threadId"] != thread_id:
            raise ValueError("Unexpected Codex thread")
        if "turnId" in params and params["turnId"] != turn_id:
            raise ValueError("Unexpected Codex turn")
        if method == "item/reasoning/summaryTextDelta":
            parts = streams.setdefault(params["itemId"], {})
            index = params["summaryIndex"]
            parts.setdefault(index, []).append(params["delta"])
        elif method in {"item/started", "item/completed"}:
            item = params["item"]
            kind = item["type"]
            if kind == "mcpToolCall":
                tool = {key: item[key] for key in ("id", "server", "tool", "arguments", "status", "error")}
                tool["type"] = "mcp_tool_call"
                if item["result"] is not None:
                    result = item["result"]
                    tool["result"] = {"content": result["content"], "structured_content": result["structuredContent"]}
                yield {"type": method.replace("/", "."), "item": tool}
            elif kind == "reasoning" and method == "item/completed":
                yield {"type": "item.completed", "item": _summary(item, streams.pop(item["id"], {}))}
            elif kind == "agentMessage" and method == "item/completed":
                yield {"type": "item.completed", "item": {"type": "agent_message", "text": item["text"]}}
            elif kind not in {"userMessage", "agentMessage", "reasoning"}:
                raise ValueError("Unexpected Codex item")
        elif method == "thread/tokenUsage/updated":
            total = params["tokenUsage"]["total"]
        elif method == "error":
            yield {"type": "error", "error": params["error"]}
        elif method == "model/rerouted":
            raise RuntimeError("Codex changed models")
        elif method == "turn/completed":
            turn = params["turn"]
            if turn["id"] != turn_id or turn["status"] != "completed":
                yield {"type": "turn.failed", "error": turn["error"]}
                return
            if streams or total is None:
                raise ValueError("Incomplete Codex summaries or usage")
            yield {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": total["inputTokens"],
                    "cached_input_tokens": total["cachedInputTokens"],
                    "output_tokens": total["outputTokens"],
                    "reasoning_output_tokens": total["reasoningOutputTokens"],
                },
            }
            return
    raise RuntimeError("Codex app server exited before completing the game")


def play(
    stdin: IO[str], lines: Iterator[str], work: Path, prompt: str, model: str, effort: str, provider: str
) -> Iterator[dict]:
    events = _messages(lines)
    _send(stdin, "initialize", {"clientInfo": {"name": "magebench", "title": "Mage Bench", "version": "1.0.0"}}, 1)
    _reply(events, 1)
    _send(stdin, "initialized", {}, None)
    _send(
        stdin,
        "thread/start",
        {
            "model": model,
            "modelProvider": provider,
            "cwd": str(work),
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "ephemeral": False,
        },
        2,
    )
    thread = _reply(events, 2)
    if thread["model"] != model or thread["modelProvider"] != provider:
        raise RuntimeError("Unexpected Codex model or provider")
    thread_id = thread["thread"]["id"]
    _send(
        stdin,
        "turn/start",
        {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
            "effort": effort,
            "summary": "detailed" if provider == "openai" else "auto",
        },
        3,
    )
    turn_id = _reply(events, 3)["turn"]["id"]
    yield from turn_events(events, thread_id, turn_id)
