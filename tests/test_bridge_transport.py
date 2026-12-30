"""The Python client attaches to a managed MCP URL without spawning a JVM."""

import asyncio
import json
import os

import httpx2
import pytest
from mcp import MCPError

from magebench.pilot.bridge_transport import SEAT_ENDPOINT, connect_to_seat
from magebench.pilot.pilot import PermanentLLMError

URL = "http://127.0.0.1:19042/mcp/private-seat"


def _mock_bridge(monkeypatch, status):
    methods = []

    async def respond(request):
        assert str(request.url) == URL
        message = json.loads(request.content)
        methods.append(message["method"])
        if message["method"] == "notifications/initialized":
            return httpx2.Response(202)
        if message["method"] == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "serverInfo": {"name": "test", "version": "1"},
                "capabilities": {"tools": {}},
            }
        else:
            if status != 200:
                return httpx2.Response(status)
            result = {"tools": []}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    client = httpx2.AsyncClient

    def build(**kwargs):
        assert kwargs["timeout"].read is None
        assert kwargs["trust_env"] is False
        return client(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", build)
    monkeypatch.setenv(SEAT_ENDPOINT, URL)
    return methods


async def test_attach_to_assigned_seat(monkeypatch, caplog):
    methods = _mock_bridge(monkeypatch, 200)
    async with connect_to_seat() as session:
        await session.initialize()
        assert (await session.list_tools()).tools == []
        assert SEAT_ENDPOINT not in os.environ
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
    assert URL not in caplog.text


async def test_revocation_exits_player_between_calls(monkeypatch):
    _mock_bridge(monkeypatch, 410)
    async with connect_to_seat() as session:
        await session.initialize()
        await session.list_tools()
        pytest.fail("player ran after revocation")
    await asyncio.sleep(0)


async def test_mcp_failures_are_not_revocation(monkeypatch):
    _mock_bridge(monkeypatch, 500)
    async with connect_to_seat() as session:
        await session.initialize()
        with pytest.raises(MCPError):
            await session.list_tools()


async def test_player_failure_survives_both_mcp_task_groups(monkeypatch):
    _mock_bridge(monkeypatch, 200)

    async def play():
        async with connect_to_seat() as session:
            await session.initialize()
            raise PermanentLLMError("Credits exhausted")

    with pytest.raises(PermanentLLMError, match="Credits exhausted"):
        await play()
