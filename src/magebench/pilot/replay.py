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
from magebench.pilot.pilot_bridge import execute_tool
from magebench.pilot.pilot_rendering import render_context, render_for_pilot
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


AsyncCallToolFn = Callable[[str, dict], Awaitable[str]]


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


def _run_meta_script_step(step: dict, *, last_tool_name: str | None, last_result_text: str | None) -> None:
    """Validate the latest tool result against an assertion-only script step."""
    assert step.get("name") == _ASSERT_ACTION_STEP, f"Unknown meta script step: {step.get('name')!r}"
    if last_result_text is None:
        raise AssertionError("assert_action requires a preceding tool result")

    try:
        data = json.loads(last_result_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise AssertionError(
            f"assert_action after {last_tool_name or '?'} requires a JSON object result, got: {last_result_text!r}"
        ) from exc

    if not isinstance(data, dict):
        raise AssertionError(
            f"assert_action after {last_tool_name or '?'} requires a JSON object result, got: {type(data).__name__}"
        )
    if not data.get("action_pending"):
        raise AssertionError(
            f"assert_action after {last_tool_name or '?'} expected action_pending=true, got: {last_result_text}"
        )

    arguments = _script_arguments(step)
    allowed = set(_ASSERT_ACTION_FIELDS) | {"message_contains"}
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
    last_board: list[dict] | None = None
    last_result_text: str | None = None
    last_tool_name: str | None = None
    seen_oracle_cards: set[str] = set()
    tool_call_count = 0

    rendered_tools = frozenset({"pass_priority", "get_action_choices", "choose_action"})

    for call in script:
        if _is_meta_script_step(call):
            _run_meta_script_step(call, last_tool_name=last_tool_name, last_result_text=last_result_text)
            continue

        name = call["name"]
        arguments = _script_arguments(call)
        tool_call_count += 1
        board_tracker.inject(name, arguments)
        result_text = await call_tool(name, arguments)
        board_tracker.extract(result_text)
        last_tool_name = name
        last_result_text = result_text

        if game_log:
            game_log.emit("tool_call", tool=name, arguments=arguments, result=result_text)

        # Build initial user message from first pass_priority result
        if tool_call_count == 1 and name == "pass_priority":
            try:
                result_data = json.loads(result_text)
                initial_message = build_initial_message(result_data)
            except (json.JSONDecodeError, TypeError):
                initial_message = "The game is starting. Call pass_priority to get your first decision."
            history.append({"role": "user", "content": initial_message})

        # Render action results the same way the real pilot does,
        # so golden prompts match what the LLM actually sees.
        display_text = result_text
        if name in rendered_tools:
            display_text, last_board = render_for_pilot(result_text, last_board, seen_oracle_cards)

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
                "content": display_text,
            }
        )

        # Check for game over
        try:
            result_data = json.loads(result_text)
            game_ended = (
                result_data.get("game_over")
                or result_data.get("player_dead")
                or result_data.get("stop_reason") == "game_over"
            )
            if game_ended:
                break
        except (json.JSONDecodeError, TypeError):
            pass

    # Capture final game state + history for prompt display.
    # skip_postscript=True skips these — used for player B to avoid racing
    # with player A's post-script calls after the game ends.
    if not skip_postscript:
        state_result = await call_tool("get_game_state", {})
        if game_log:
            game_log.emit("tool_call", tool="get_game_state", arguments={}, result=state_result)
        state_call_id = f"call_{tool_call_count + 1}"
        history.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": state_call_id,
                        "type": "function",
                        "function": {
                            "name": "get_game_state",
                            "arguments": json.dumps({}),
                        },
                    }
                ],
            }
        )
        history.append(
            {
                "role": "tool",
                "tool_call_id": state_call_id,
                "content": state_result,
            }
        )

        history_result = await call_tool("get_game_history", {})
        if game_log:
            game_log.emit(
                "tool_call",
                tool="get_game_history",
                arguments={},
                result=history_result,
            )
        history_call_id = f"call_{tool_call_count + 2}"
        history.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": history_call_id,
                        "type": "function",
                        "function": {
                            "name": "get_game_history",
                            "arguments": json.dumps({}),
                        },
                    }
                ],
            }
        )
        history.append(
            {
                "role": "tool",
                "tool_call_id": history_call_id,
                "content": history_result,
            }
        )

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

                async def call_tool(name: str, arguments: dict) -> str:
                    return await execute_tool(session, name, arguments)

                prompt = await execute_replay_script(
                    call_tool, script, system_prompt, game_log, skip_postscript=skip_postscript
                )
                prompt_path = game_dir / f"{username}_golden_prompt.json"
                prompt_path.write_text(json.dumps(prompt, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
                logger.info("[replay] Prompt written to %s", prompt_path)
                outcome = json.loads(await execute_tool(session, "concede", {}))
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
