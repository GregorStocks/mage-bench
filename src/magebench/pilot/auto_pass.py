"""Keep passing for a pilot until the game ends or the player is eliminated."""

import asyncio
import json

from mcp import ClientSession

from magebench.common.log import get_logger
from magebench.pilot.pilot_bridge import execute_tool
from magebench.pilot.tool_error import ToolExecutionError

logger = get_logger(__name__)

MAX_AUTO_PASS_ITERATIONS = 500  # ~80+ min at 10s/iteration
MAX_CONSECUTIVE_ERRORS = 20  # 20 * 5s = ~100s of continuous failure


async def auto_pass_loop(
    session: ClientSession,
    label: str,
    max_iterations: int = MAX_AUTO_PASS_ITERATIONS,
    max_consecutive_errors: int = MAX_CONSECUTIVE_ERRORS,
) -> None:
    """A dead connection or exhausted retry budget must fail the seat."""
    consecutive_errors = 0
    for _ in range(max_iterations):
        result = json.loads(await execute_tool(session, "pass_priority", {}))
        if result.get("game_over") or result.get("player_dead"):
            logger.info("[%s] Game over detected, exiting auto-pass loop", label)
            return
        if "error" in result:
            consecutive_errors += 1
            logger.warning("[%s] Auto-pass error: %s", label, result["error"])
            if consecutive_errors >= max_consecutive_errors:
                raise ToolExecutionError(f"Too many consecutive errors in auto-pass: {result['error']}")
            await asyncio.sleep(5)
        else:
            consecutive_errors = 0
    raise ToolExecutionError(f"Auto-pass reached {max_iterations} iterations without game over")
