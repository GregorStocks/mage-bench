"""Attach one Python competitor to the service's game-specific player URL."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SEAT_ENDPOINT = "MAGEBENCH_SEAT_ENDPOINT"


@asynccontextmanager
async def connect_to_seat() -> AsyncIterator[ClientSession]:
    """The service revokes the URL at game end, including between two tool calls."""
    endpoint = os.environ.pop(SEAT_ENDPOINT)
    # A player URL is a credential. The SDK logs its URL at DEBUG, HTTPX at INFO.
    logging.getLogger("mcp.client.streamable_http").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    async def check_seat(response: httpx2.Response) -> None:
        # The SDK maps HTTP errors to generic MCP errors. End the player
        # on 410 only, leaving the outcome to the controller's /await response.
        if response.status_code == 410:
            seat.cancel()

    try:
        # pass_priority can block while another seat is thinking for several minutes.
        with anyio.CancelScope() as seat:
            async with (
                httpx2.AsyncClient(
                    timeout=httpx2.Timeout(30.0, read=None), trust_env=False, event_hooks={"response": [check_seat]}
                ) as client,
                streamable_http_client(endpoint, http_client=client) as (read, write),
                ClientSession(read, write) as session,
            ):
                yield session
    except ExceptionGroup as errors:
        # MCP runs nested task groups. Keep player exceptions (in particular
        # permanent API failures) intact when no other task also failed.
        error: Exception = errors
        while isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
            error = error.exceptions[0]
        raise error from None
