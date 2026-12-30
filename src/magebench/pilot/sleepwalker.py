"""Sleepwalker: MCP-based XMage player that plays automatically and sends occasional chat messages."""

import argparse
import asyncio
import json
import random
import sys
import time

from magebench.common.log import get_logger, setup_logging
from magebench.pilot.bridge_transport import connect_to_seat
from magebench.pilot.pilot_bridge import execute_tool

logger = get_logger(__name__)

SLEEPY_NOISES = [
    "zzz",
    "zzzz",
    "zzzzz",
    "zzzzzz",
    "*snore*",
    "*mumble*",
    "...huh?",
    "*yawn*",
    "five more minutes...",
    "mmmph",
    "*drool*",
]


def get_sleepy_noise() -> str:
    """Return a random sleepy noise for chat messages."""
    return random.choice(SLEEPY_NOISES)


ACTION_DELAY_SECS = 0.5
CHAT_INTERVAL_SECS = 30


def _sleepy_action(status: dict) -> dict:
    """Decline optional actions and take the first legal required choice."""
    match status["response_type"]:
        case "select" | "boolean":
            return {"choice": "no"}
        case "index":
            return {"choice": "no" if status.get("can_cancel") else "0"}
        case "pile":
            return {"pile": 1}
        case "amount":
            return {"amount": status["min"]}
        case "multi_amount":
            return {"amounts": [item["default"] for item in status["items"]]}
        case unknown:
            raise ValueError(f"Unknown response type {unknown!r}")


async def run_sleepwalker(username: str) -> None:
    """Pass until the bridge requires an explicit decision."""
    logger.info("[sleepwalker] Starting for %s", username)
    async with connect_to_seat() as session:
        await session.initialize()
        last_chat = time.monotonic()
        while True:
            status = json.loads(await execute_tool(session, "pass_priority", {"until": "end_of_turn"}))
            if status.get("game_over") or status.get("player_dead"):
                return
            if status.get("error"):
                raise RuntimeError(status["error"])
            if status.get("action_pending"):
                await asyncio.sleep(ACTION_DELAY_SECS)
                response = json.loads(await execute_tool(session, "choose_action", _sleepy_action(status)))
                if response.get("game_over") or response.get("player_dead"):
                    return
                if not response["success"]:
                    raise RuntimeError(f"Sleepwalker action rejected: {response['error']}")
            if time.monotonic() - last_chat >= CHAT_INTERVAL_SECS:
                await execute_tool(session, "send_chat_message", {"message": get_sleepy_noise()})
                last_chat = time.monotonic()


def main() -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description="Sleepwalker MCP client for a service seat")
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    asyncio.run(run_sleepwalker(args.username))
    return 0


if __name__ == "__main__":
    sys.exit(main())
