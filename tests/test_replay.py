from contextlib import nullcontext
from unittest.mock import AsyncMock

import pytest

from magebench.pilot import replay
from magebench.pilot.pilot_bridge import ToolResult
from magebench.pilot.replay import execute_replay_script


@pytest.mark.asyncio
async def test_execute_replay_script_skips_assert_action_steps():
    calls: list[tuple[str, dict]] = []

    async def fake_call_tool(name: str, arguments: dict) -> ToolResult:
        calls.append((name, dict(arguments)))
        return ToolResult(
            "Allocate damage",
            {
                "action_pending": True,
                "action_type": "GAME_GET_MULTI_AMOUNT",
                "response_type": "multi_amount",
                "message": "Assign damage",
            },
        )

    prompt = await execute_replay_script(
        fake_call_tool,
        [
            {"name": "pass_priority", "arguments": {}},
            {
                "name": "assert_action",
                "arguments": {
                    "action_type": "GAME_GET_MULTI_AMOUNT",
                    "response_type": "multi_amount",
                },
            },
        ],
        system_prompt="System prompt",
        skip_postscript=True,
    )

    assert calls == [("pass_priority", {})]
    tool_names = [tc["function"]["name"] for msg in prompt for tc in msg.get("tool_calls", [])]
    assert tool_names == ["pass_priority"]
    assert prompt[-1]["content"] == "Allocate damage"


@pytest.mark.asyncio
async def test_execute_replay_script_assert_action_raises_on_mismatch():
    async def fake_call_tool(_name: str, _arguments: dict) -> ToolResult:
        return ToolResult(
            "Attack", {"action_pending": True, "action_type": "GAME_SELECT", "message": "Select attackers"}
        )

    with pytest.raises(
        AssertionError,
        match="expected action_type='GAME_GET_MULTI_AMOUNT', got 'GAME_SELECT'",
    ):
        await execute_replay_script(
            fake_call_tool,
            [
                {"name": "pass_priority", "arguments": {}},
                {
                    "name": "assert_action",
                    "arguments": {"action_type": "GAME_GET_MULTI_AMOUNT"},
                },
            ],
            system_prompt="System prompt",
            skip_postscript=True,
        )


@pytest.mark.asyncio
async def test_execute_replay_script_requires_arguments() -> None:
    async def fake_call_tool(_name: str, _arguments: dict) -> ToolResult:
        raise AssertionError("should not be called")

    with pytest.raises(AssertionError, match="missing arguments"):
        await execute_replay_script(
            fake_call_tool,
            [{"name": "pass_priority"}],
            system_prompt="System prompt",
            skip_postscript=True,
        )


async def test_replay_fails_if_bridge_rejects_concession(monkeypatch, tmp_path):
    session = AsyncMock()
    session.list_tools.return_value.tools = []
    monkeypatch.setattr(replay, "connect_to_seat", lambda: nullcontext(session))
    call = AsyncMock(return_value=ToolResult("Rejected", {"success": False}))
    monkeypatch.setattr(replay, "execute_tool", call)

    with pytest.raises(RuntimeError, match="Alice did not confirm game end"):
        await replay.run_replay("Alice", [], tmp_path, skip_postscript=True)
    call.assert_awaited_once_with(session, "concede", {})
