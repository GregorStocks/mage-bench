"""Host-side policy for one external seat. Treat even the container entrypoint as untrusted."""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

from magebench.common.llm_cost import llm_base_url, pinned_openrouter_route, required_api_key_env
from magebench.game.agent_trace import external_trace
from magebench.orchestration.config import ExternalPlayer
from magebench.orchestration.game_service import Seat

_MAX_FRAME = 16 * 1024 * 1024
_MAX_TRACE = 128 * 1024 * 1024
_MAX_PENDING = 8
# Deliberately exclude alternate models, routing overrides and hosted plugins.
_CHAT_FIELDS = {
    "model",
    "messages",
    "stream",
    "stream_options",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "reasoning",
    "reasoning_effort",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "stop",
    "seed",
    "response_format",
}


@dataclass(frozen=True)
class SeatRelay:
    seat: Seat
    player: ExternalPlayer
    api_key: str | None = field(repr=False)

    @classmethod
    def prepare(cls, seat: Seat, player: ExternalPlayer) -> SeatRelay:
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/mcp/[a-zA-Z0-9-]+", seat.endpoint):
            raise ValueError(f"Expected a local MCP endpoint for {seat.name}")
        key = None
        if player.inference is not None:
            variable = required_api_key_env(player.inference.provider)
            key = os.environ.get(variable)
            if not key or not re.fullmatch(r"[!-~]+", key):
                raise ValueError(f"External player {seat.name} requires {variable} on the host")
        return cls(seat, player, key)

    @property
    def secrets(self) -> tuple[str, ...]:
        if self.api_key is None:
            return (self.seat.endpoint,)
        return self.seat.endpoint, self.api_key

    def request(self, route: str, body: object) -> httpx2.Request | None:
        """Construct a new request. Never accept a URL, HTTP method or headers from the guest."""
        if not isinstance(body, dict):
            return None
        headers = {}
        if route == "mcp":
            method = body.get("method")
            if body.get("jsonrpc") != "2.0":
                return None
            if method == "tools/call":
                params = body.get("params")
                if not isinstance(params, dict) or params.get("name") not in self.player.tools:
                    return None
            elif method not in ("initialize", "notifications/initialized", "tools/list"):
                return None
            url = self.seat.endpoint
            # A pass can block for the rest of the game. The controller owns its deadline.
            timeout = httpx2.Timeout(30, read=None)
        elif route == "chat" and self.player.inference is not None:
            inference = self.player.inference
            if body.get("model") != inference.model or body.keys() - _CHAT_FIELDS:
                return None
            if not isinstance(body.get("messages"), list):
                return None
            if inference.reasoning_effort is not None and (
                "reasoning_effort" in body or body.get("reasoning") != {"effort": inference.reasoning_effort}
            ):
                return None
            if inference.openrouter_provider is not None:
                body = {**body, **pinned_openrouter_route(inference.openrouter_provider)}
            if "tools" in body and (
                not isinstance(body["tools"], list)
                or any(not isinstance(t, dict) or t.get("type") != "function" for t in body["tools"])
            ):
                return None
            assert self.api_key is not None
            url = llm_base_url(inference.provider) + "/chat/completions"
            headers["Authorization"] = f"Bearer {self.api_key}"
            timeout = httpx2.Timeout(self.player.decision_timeout_seconds)
        else:
            return None
        return httpx2.Request("POST", url, headers=headers, json=body, extensions={"timeout": timeout.as_dict()})

    async def _forward(self, transport: httpx2.AsyncBaseTransport, writer: asyncio.StreamWriter, frame: dict) -> None:
        async def send(*fields: object) -> None:
            writer.write((json.dumps([frame["id"], *fields], ensure_ascii=False) + "\n").encode())
            await writer.drain()

        async def send_content(text: str) -> None:
            if any(secret in text for secret in self.secrets):
                raise ValueError("Upstream response contained a private credential")
            await send(text)

        request = self.request(frame["route"], frame["body"])
        if request is None:
            await send(403, "application/json")
        else:
            # A bare transport has no redirect, cookie, proxy or request-URL logging policy.
            response = await transport.handle_async_request(request)
            try:
                stream = "content-type" in response.headers and response.headers["content-type"].startswith(
                    "text/event-stream"
                )
                await send(response.status_code, "text/event-stream" if stream else "application/json")
                # Only the status crosses for failures, including revoked seats (410).
                # Provider diagnostics and response headers can contain credentials.
                if response.is_success:
                    if stream:
                        async for line in response.aiter_lines():
                            await send_content(line + "\n")
                    else:
                        await send_content((await response.aread()).decode("utf-8"))
            finally:
                await response.aclose()
        await send(None)

    async def run(self, channel: socket.socket, game_dir: Path) -> None:
        """Handle concurrent calls, including a second call while pass_priority blocks."""
        reader, writer = await asyncio.open_unix_connection(sock=channel, limit=_MAX_FRAME)
        pending: set[asyncio.Task[None]] = set()
        trace_bytes = 0
        try:
            with external_trace(game_dir, self.seat.name, self.secrets) as capture:
                async with httpx2.AsyncHTTPTransport(trust_env=False) as transport, asyncio.TaskGroup() as group:
                    while line := await reader.readline():
                        frame = json.loads(line)
                        if "trace" in frame:
                            trace_bytes += len(line)
                            if trace_bytes > _MAX_TRACE:
                                raise ValueError("Seat exceeded the native trace size limit")
                            capture(frame["trace"])
                        else:
                            if type(frame["id"]) is not int or len(pending) >= _MAX_PENDING:
                                raise ValueError("Invalid or excessive concurrent requests")
                            task = group.create_task(self._forward(transport, writer, frame))
                            pending.add(task)
                            task.add_done_callback(pending.discard)
                    for task in pending:
                        task.cancel()
        except ExceptionGroup as errors:
            error: BaseException = errors
            while isinstance(error, BaseExceptionGroup):
                error = error.exceptions[0]
            raise RuntimeError(f"Seat relay for {self.seat.name} failed: {error}") from errors
        finally:
            writer.close()
            await writer.wait_closed()
