"""Replay pilot: drives an XMage game with scripted MCP tool calls.

Instead of an LLM making decisions, the replay pilot executes a predefined
sequence of tool calls against the real MCP bridge. After the script is
exhausted, it captures the LLM prompt (what the LLM would see at that point)
and concedes the game.

Used by golden prompt tests to produce realistic game histories with
deterministic, reproducible tool call sequences.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from magebench.common.log import get_logger, setup_logging
from magebench.game.game_log import GameLogWriter
from magebench.pilot.bridge_transport import connect_to_seat
from magebench.pilot.pilot import build_initial_message
from magebench.pilot.pilot_bridge import ToolResult, execute_tool
from magebench.pilot.pilot_rendering import render_context
from magebench.pilot.pilot_state import BoardCursorTracker
from magebench.pilot.prompts import load_prompts

logger = get_logger(__name__)
_ASSERT_ACTION_STEP = "assert_action"
_ASSERT_ACTION_FIELDS = ("action_type", "response_type", "combat_phase", "stop_reason")


def _load_default_system_prompt() -> str:
    """Load the default system prompt from prompts.json."""
    prompts = load_prompts(None)
    assert "default" in prompts, "prompts.json must contain a 'default' key"
    return prompts["default"]


AsyncCallToolFn = Callable[[str, dict], Awaitable[ToolResult]]


def _is_meta_script_step(step: dict) -> bool:
    """Return True for replay-script steps that validate state instead of calling tools."""
    return step.get("name") == _ASSERT_ACTION_STEP


def _script_arguments(step: dict) -> dict:
    """Return a replay-script step's arguments, asserting on malformed steps."""
    assert "arguments" in step, f"Replay step {step.get('name', '?')!r} missing arguments"
    arguments = step["arguments"]
    assert isinstance(arguments, dict), (
        f"Replay step {step.get('name', '?')!r} arguments must be an object, got {arguments!r}"
    )
    return dict(arguments)


def _run_meta_script_step(step: dict, *, last_tool_name: str | None, last_result: dict | None) -> None:
    """Validate the latest tool result against an assertion-only script step."""
    assert step.get("name") == _ASSERT_ACTION_STEP, f"Unknown meta script step: {step.get('name')!r}"
    if last_result is None:
        raise AssertionError("assert_action requires a preceding tool result")

    data = last_result
    if not data.get("action_pending"):
        raise AssertionError(
            f"assert_action after {last_tool_name or '?'} expected action_pending=true, got: {last_result}"
        )

    arguments = _script_arguments(step)
    allowed = set(_ASSERT_ACTION_FIELDS) | {"message_contains", "blockers_by_attacker"}
    unknown = sorted(set(arguments) - allowed)
    if unknown:
        raise AssertionError(f"assert_action got unsupported arguments: {', '.join(unknown)}")

    for field in _ASSERT_ACTION_FIELDS:
        if field in arguments and data.get(field) != arguments[field]:
            raise AssertionError(
                f"assert_action after {last_tool_name or '?'} expected {field}={arguments[field]!r}, "
                f"got {data.get(field)!r}"
            )

    if "message_contains" in arguments:
        message = data.get("message")
        expected = arguments["message_contains"]
        if not isinstance(message, str) or expected not in message:
            raise AssertionError(
                f"assert_action after {last_tool_name or '?'} expected message containing {expected!r}, got {message!r}"
            )

    if "blockers_by_attacker" in arguments:
        expected = arguments["blockers_by_attacker"]
        actual = {
            attacker["id"]: [blocker["id"] for blocker in group["blockers"]]
            for group in data["combat"]
            if group["blocked"]
            for attacker in group["attackers"]
        }
        if actual != expected:
            raise AssertionError(
                f"assert_action after {last_tool_name or '?'} expected blockers_by_attacker={expected!r}, "
                f"got {actual!r}"
            )


async def execute_replay_script(
    call_tool: AsyncCallToolFn,
    script: list[dict],
    system_prompt: str,
    game_log: GameLogWriter | None = None,
    *,
    skip_postscript: bool = False,
) -> list[dict]:
    """Execute a replay script and return the captured prompt messages.

    This is the shared core of both ``run_replay`` (assigned MCP seat) and
    the persistent-session path in golden_helpers. The ``call_tool`` callable
    abstracts over the transport — async MCP SDK or sync JSON-RPC (wrapped).
    """
    history: list[dict] = []
    board_tracker = BoardCursorTracker()
    last_result: dict | None = None
    last_tool_name: str | None = None
    tool_call_count = 0

    async def run_tool(name: str, arguments: dict) -> dict:
        nonlocal tool_call_count
        tool_call_count += 1
        board_tracker.inject(name, arguments)
        result = await call_tool(name, arguments)
        board_tracker.extract(result.data)
        if game_log:
            game_log.emit("tool_call", tool=name, arguments=arguments, result=result.log_json())
        if tool_call_count == 1 and name == "pass_priority":
            history.append({"role": "user", "content": build_initial_message(result.data)})

        # Add assistant tool call + tool result to history
        tool_call_id = f"call_{tool_call_count}"
        history.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": tool_call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(arguments),
                        },
                    }
                ],
            }
        )
        history.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": result.text,
            }
        )

        return result.data

    for call in script:
        if _is_meta_script_step(call):
            _run_meta_script_step(call, last_tool_name=last_tool_name, last_result=last_result)
            continue

        last_tool_name = call["name"]
        last_result = await run_tool(last_tool_name, _script_arguments(call))
        if (
            last_result.get("game_over")
            or last_result.get("player_dead")
            or last_result.get("stop_reason") == "game_over"
        ):
            break

    # Opponent scripts skip the postscript to avoid racing the other player's concession.
    if not skip_postscript:
        await run_tool("get_game_state", {})
        await run_tool("get_game_history", {})

    return render_context(history, system_prompt, state_summary="")


async def run_replay(
    username: str,
    script: list[dict],
    game_dir: Path,
    *,
    skip_postscript: bool = False,
) -> None:
    """Execute scripted calls, capture the prompt and concede if the game is still running."""
    system_prompt = _load_default_system_prompt()
    with GameLogWriter(game_dir, username) as game_log:
        try:
            async with connect_to_seat() as session:
                await session.initialize()
                tools = await session.list_tools()
                game_log.emit("game_start", available_tools=[tool.name for tool in tools.tools])

                async def call_tool(name: str, arguments: dict) -> ToolResult:
                    return await execute_tool(session, name, arguments)

                prompt = await execute_replay_script(
                    call_tool, script, system_prompt, game_log, skip_postscript=skip_postscript
                )
                prompt_path = game_dir / f"{username}_golden_prompt.json"
                prompt_path.write_text(json.dumps(prompt, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
                logger.info("[replay] Prompt written to %s", prompt_path)
                outcome = (await execute_tool(session, "concede", {})).data
                if not outcome["success"]:
                    raise RuntimeError(f"{username} did not confirm game end")
        finally:
            game_log.emit("game_end")


def main() -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description="Run a script on an assigned XMage service seat")
    parser.add_argument("--username", required=True)
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--game-dir", type=Path, required=True)
    parser.add_argument("--skip-postscript", action="store_true", help="Skip final state and history calls")
    args = parser.parse_args()
    asyncio.run(
        run_replay(
            args.username, json.loads(args.script.read_text()), args.game_dir, skip_postscript=args.skip_postscript
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
