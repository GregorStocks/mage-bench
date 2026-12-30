"""Prompt rendering and context-window helpers for the pilot loop."""

import json

from mcp import ClientSession

from magebench.pilot.pilot_bridge import ToolExecutionError, execute_tool

# Context window management.
# History is append-only; before each LLM call we render a bounded context
# window from history: recent messages at full fidelity, older messages
# with tool results summarised to save tokens.
CONTEXT_RECENT_COUNT = 40
CONTEXT_SUMMARY_COUNT = 20
TOOL_SUMMARY_TRIGGER_CHARS = 200
RENDER_INTERVAL = 5

_CACHE_BREAKPOINT_MARKER = "All cards listed are playable right now."


def _summarize_tool_result(tool_name: str, content: str) -> str:
    """Compress a tool result to a short summary for older context entries."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content

    if tool_name == "pass_priority":
        if data.get("player_dead"):
            return "player_dead"
        if data.get("action_pending"):
            stop = data.get("stop_reason")
            action_type = data.get("action_type", "?")
            parts = []
            if stop:
                parts.append(f"action_pending({action_type}, {stop})")
            else:
                parts.append(f"action_pending({action_type})")
            resp_type = data.get("response_type")
            if resp_type:
                parts.append(resp_type)
            choices = data.get("choices")
            if choices:
                names = [c.get("name", c.get("description", "?"))[:30] for c in choices[:3]]
                parts.append(f"{len(choices)} choices: {', '.join(names)}")
            msg = data.get("message")
            if msg and not choices:
                parts.append(msg[:60])
            return "; ".join(parts)
        stop = data.get("stop_reason")
        if isinstance(stop, str) and stop:
            return stop
        return "passed"

    if tool_name == "choose_action":
        if data.get("success"):
            summary = f"OK: {data.get('action_taken', '?')}"
            if data.get("mana_plan_set"):
                summary += f" (mana_plan: {data.get('mana_plan_size', '?')} entries)"
            return summary
        return f"FAIL: {data.get('error', '?')[:100]}"

    if tool_name == "get_action_choices":
        parts = [data.get("action_type", "?")]
        resp_type = data.get("response_type")
        if resp_type:
            parts.append(resp_type)
        choices = data.get("choices")
        if choices:
            names = [c.get("name", c.get("description", "?"))[:30] for c in choices[:3]]
            parts.append(f"{len(choices)} choices: {', '.join(names)}")
        msg = data.get("message")
        if msg and not choices:
            parts.append(msg[:60])
        return "; ".join(parts)

    if tool_name == "get_game_state":
        parts = []
        if "turn" in data:
            parts.append(f"T{data['turn']}")
        if "phase" in data:
            parts.append(data["phase"])
        players = data.get("players")
        if players is not None:
            for p in players:
                name = p.get("name", "?")
                life = p.get("life", "?")
                bf_zone = p.get("battlefield")
                bf = len(bf_zone) if bf_zone is not None else 0
                parts.append(f"{name}:{life}hp/{bf}perm")
        return "; ".join(parts) if parts else content

    if tool_name == "get_game_log":
        total = data.get("total_length", "?")
        truncated = data.get("truncated", False)
        since = data.get("since_turn")
        log_text = data.get("log")
        prefix = f"log({total} chars"
        if since is not None:
            prefix += f", since_turn={since}"
        if truncated:
            prefix += ", truncated"
        prefix += "): "
        if log_text:
            lines = [line.strip() for line in log_text.splitlines() if line.strip()]
            if lines:
                excerpt = " / ".join(lines[:4])
                if len(lines) > 4:
                    excerpt += " / ..."
                return prefix + excerpt
        return prefix.rstrip(": ")

    return content


def _find_tool_name(history: list[dict], tool_result_idx: int, tool_call_id: str) -> str:
    """Find the tool name for a tool result by searching backward for its assistant message."""
    for idx in range(tool_result_idx - 1, -1, -1):
        msg = history[idx]
        if msg.get("role") != "assistant":
            continue
        tool_calls = msg.get("tool_calls")
        if tool_calls is None:
            continue
        for tool_call in tool_calls:
            if tool_call.get("id") != tool_call_id:
                continue
            function = tool_call.get("function")
            assert isinstance(function, dict), (
                f"assistant tool call {tool_call_id!r} missing function payload: {tool_call!r}"
            )
            name = function.get("name")
            assert isinstance(name, str), f"assistant tool call {tool_call_id!r} missing function name: {tool_call!r}"
            return name
        break
    return ""


def extract_last_reasoning(history: list[dict]) -> str:
    """Extract the last assistant reasoning text from history (for context resets)."""
    for msg in reversed(history):
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str) and content:
            return content[:300]
    return ""


def build_reset_message(base_text: str, last_reasoning: str) -> str:
    """Build the user message for a context reset."""
    parts = [base_text]
    if last_reasoning:
        parts.append(f"Before your context was reset, you were thinking: {last_reasoning}")
    return "\n\n".join(parts)


def _with_cache_control(msg: dict, cache_control: dict) -> dict:
    """Return a copy of msg with cache_control added to its content."""
    role = msg["role"]
    content = msg.get("content")

    if role in ("user", "tool"):
        if isinstance(content, str):
            return {
                **msg,
                "content": [{"type": "text", "text": content, "cache_control": cache_control}],
            }
        if isinstance(content, list):
            new_content = [dict(block) for block in content]
            for block in reversed(new_content):
                if isinstance(block, dict) and block.get("type") == "text":
                    block["cache_control"] = cache_control
                    break
            return {**msg, "content": new_content}
    elif role == "assistant" and isinstance(content, str) and content:
        return {
            **msg,
            "content": [{"type": "text", "text": content, "cache_control": cache_control}],
        }

    return msg


def _message_text(msg: dict) -> str:
    """Extract concatenated text content from a rendered message."""
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text")
    return ""


def _find_cache_breakpoint_idx(messages: list[dict]) -> int:
    """Return the message index that ends the stable cacheable prefix."""
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].get("role") == "user" and _CACHE_BREAKPOINT_MARKER in _message_text(messages[idx]):
            return idx
    return len(messages) - 1


def render_context(
    history: list[dict],
    system_prompt: str,
    state_summary: str,
    cache_control: dict | None = None,
) -> list[dict]:
    """Build the LLM messages list from append-only history."""
    messages: list[dict]
    if cache_control:
        messages = [
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": cache_control,
                    }
                ],
            }
        ]
    else:
        messages = [{"role": "system", "content": system_prompt}]

    if len(history) <= CONTEXT_RECENT_COUNT:
        messages.extend(history)
        return messages

    recent_start = len(history) - CONTEXT_RECENT_COUNT
    while recent_start > 0 and history[recent_start].get("role") == "tool":
        recent_start -= 1

    summary_start = max(0, recent_start - CONTEXT_SUMMARY_COUNT)
    while summary_start > 0 and history[summary_start].get("role") == "tool":
        summary_start -= 1

    for idx in range(summary_start, recent_start):
        msg = history[idx]
        if msg.get("role") == "tool" and len(msg["content"]) > TOOL_SUMMARY_TRIGGER_CHARS:
            tool_name = _find_tool_name(history, idx, msg["tool_call_id"])
            messages.append({**msg, "content": _summarize_tool_result(tool_name, msg["content"])})
        else:
            messages.append(msg)

    bridge_text = (
        f"{state_summary}"
        "Continue playing. Call pass_priority to get your next decision, "
        "then choose_action to respond. "
        "All cards listed are playable right now. "
        "Play cards with choice=pN, pass with choice=no."
    )
    if cache_control:
        messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": bridge_text,
                        "cache_control": cache_control,
                    }
                ],
            }
        )
    else:
        messages.append({"role": "user", "content": bridge_text})

    messages.extend(history[recent_start:])
    return messages


async def _fetch_state_summary(session: ClientSession) -> str:
    """Fetch a compact game state summary for context bridging."""
    state_data = (await execute_tool(session, "get_game_state", {})).data
    if "error" in state_data:
        raise ToolExecutionError(f"get_game_state returned error: {state_data['error']}")
    parts: list[str] = []
    if "turn" in state_data:
        parts.append(f"Turn {state_data['turn']}")
    if "phase" in state_data:
        parts.append(state_data["phase"])
    for player in state_data["players"]:
        name = player.get("name", "?")
        life = player.get("life", "?")
        battlefield = player.get("battlefield")
        permanents = len(battlefield) if battlefield is not None else 0
        hand = player.get("hand_count", player.get("hand_size", "?"))
        parts.append(f"{name}: {life}hp, {permanents} permanents, {hand} cards")
    return "Current game state: " + "; ".join(parts) + ". "
