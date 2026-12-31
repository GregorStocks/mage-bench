"""Exercise the host side directly. A guest can bypass its loopback HTTP client."""

import asyncio
import json
import socket
from dataclasses import replace

import httpx2
import pytest

from magebench.game.competitors import Harness
from magebench.orchestration.config import ExternalPlayer, InferenceRoute
from magebench.orchestration.game_service import Seat
from magebench.orchestration.seat_relay import SeatRelay
from tests.fixtures.seat_client import IMAGE

SEAT = Seat("Alpha", "worker", "http://127.0.0.1:19042/mcp/one-seat")
PLAYER = ExternalPlayer(
    "Alpha", ["play"], "Win", ["pass_priority"], 60, IMAGE, None, Harness(name="test-cli", version="1")
)
KEY = "host-only-api-key"
ROUTE = InferenceRoute("openrouter", "test/model")
CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "pass_priority", "arguments": {}, "_meta": {"response_seq": 2, "model_call_id": "a"}},
}


def test_mcp_is_pinned_to_the_supplied_seat_and_tools(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    relay = SeatRelay.prepare(SEAT, PLAYER)
    assert relay.api_key is None
    request = relay.request("mcp", CALL)
    assert request.method == "POST" and str(request.url) == SEAT.endpoint
    assert json.loads(request.content) == CALL
    assert "authorization" not in request.headers
    for route in ("chat", "http://host.docker.internal/", "/watch", "/games", "/mcp/other-seat"):
        assert relay.request(route, CALL) is None
    for method in ("magebench/seatStatus", "join_table", "admin", "shutdown"):
        assert relay.request("mcp", {**CALL, "method": method}) is None
    for params in (None, [], {}, {"name": "concede"}, {"name": "pass_priority "}):
        assert relay.request("mcp", {**CALL, "params": params}) is None
    assert relay.request("mcp", [CALL]) is None
    with pytest.raises(ValueError, match="local MCP"):
        SeatRelay.prepare(replace(SEAT, endpoint="http://127.0.0.1:19042/games"), PLAYER)


@pytest.mark.parametrize(
    "value",
    [
        "openrouter",
        {},
        {"provider": "openrouter", "key": KEY, "model": "test"},
        {"provider": "http://other", "model": "x"},
        {"provider": "openrouter", "model": ""},
        {"provider": "openrouter", "model": "test", "openrouterProvider": None},
        {"provider": "openai", "model": "test", "openrouterProvider": "other"},
        {"provider": "openai", "model": "test", "reasoningEffort": "low"},
        {"provider": "openrouter", "model": "test", "reasoningEffort": "invalid"},
    ],
)
def test_inference_route_has_no_arbitrary_destinations_or_credentials(value):
    with pytest.raises(ValueError, match="inference"):
        InferenceRoute.parse(value)


def test_pinned_route_forbids_changes_to_effort_provider_and_tier(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    inference = replace(ROUTE, openrouter_provider="openai", reasoning_effort="low")
    relay = SeatRelay.prepare(SEAT, replace(PLAYER, inference=inference))
    body = {"model": ROUTE.model, "messages": []}
    assert relay.request("chat", body) is None
    body["reasoning"] = {"effort": "low"}
    for override in (
        {"reasoning": {"effort": "high"}},
        {"reasoning_effort": "high"},
        {"provider": {"order": ["other"]}},
        {"service_tier": "flex"},
    ):
        assert relay.request("chat", {**body, **override}) is None
    request = relay.request("chat", body)
    assert json.loads(request.content) == {
        **body,
        "provider": {"order": ["openai"], "allow_fallbacks": False},
        "service_tier": "default",
    }


def test_chat_uses_the_configured_model_and_host_authentication(monkeypatch):
    player = replace(PLAYER, inference=ROUTE)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        SeatRelay.prepare(SEAT, player)
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    relay = SeatRelay.prepare(SEAT, player)
    body = {"model": "test/model", "messages": [], "stream": True}
    for fields in (
        {"models": ["other"]},
        {"route": "other"},
        {"model": "other"},
        {"provider": {"order": ["other"]}},
        {"plugins": []},
        {"tools": [{"type": "web_search"}]},
        {"messages": None},
    ):
        assert relay.request("chat", {**body, **fields}) is None
    assert KEY not in repr(relay) and SEAT.endpoint not in repr(relay)
    request = relay.request("chat", body)
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert json.loads(request.content) == body
    assert "authorization" not in relay.request("mcp", CALL).headers


async def test_relay_rejects_credentials_in_successful_responses(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    relay = SeatRelay.prepare(SEAT, replace(PLAYER, inference=ROUTE))

    def reply(request):
        return httpx2.Response(200, json={"echo": request.headers["authorization"]})

    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(reply))
    host, guest = socket.socketpair()
    reader, writer = await asyncio.open_unix_connection(sock=guest)
    frame = {"route": "chat", "id": 1, "body": {"model": ROUTE.model, "messages": []}}
    writer.write(json.dumps(frame).encode() + b"\n")
    async with asyncio.timeout(5):
        with pytest.raises(RuntimeError, match="private credential") as error:
            await relay.run(host, tmp_path)
        assert KEY not in str(error.value)
        assert KEY.encode() not in await reader.read()
    writer.close()
    await writer.wait_closed()


@pytest.mark.parametrize(("limit", "message"), [(8, "size limit"), (1024, "Invalid native trace for Alpha at line 1")])
async def test_invalid_trace_fails_the_relay(tmp_path, monkeypatch, limit, message):
    monkeypatch.setattr("magebench.orchestration.seat_relay._MAX_TRACE", limit)
    host, guest = socket.socketpair()
    with guest:
        guest.sendall(b'{"trace":"malformed"}\n')
        async with asyncio.timeout(5):
            with pytest.raises(RuntimeError, match=message):
                await SeatRelay.prepare(SEAT, PLAYER).run(host, tmp_path)


async def test_simultaneous_calls_keep_distinct_replies_and_do_not_follow_redirects(tmp_path, monkeypatch):
    relay = SeatRelay.prepare(SEAT, PLAYER)
    blocked = asyncio.Event()
    resume = asyncio.Event()
    requests = []

    async def reply(request):
        requests.append(str(request.url))
        method = json.loads(request.content)["method"]
        if method == "tools/call":
            blocked.set()
            await resume.wait()
            return httpx2.Response(410)
        return httpx2.Response(307, headers={"Location": "http://another-seat"}, text="private diagnostic")

    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(reply))
    host, guest = socket.socketpair()
    reader, writer = await asyncio.open_unix_connection(sock=guest)
    task = asyncio.create_task(relay.run(host, tmp_path))

    async def invoke(seq, body):
        writer.write(json.dumps({"route": "mcp", "id": seq, "body": body}).encode() + b"\n")
        await writer.drain()

    try:
        async with asyncio.timeout(5):
            await invoke(1, CALL)
            await blocked.wait()
            await invoke(2, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert json.loads(await reader.readline()) == [2, 307, "application/json"]
            assert json.loads(await reader.readline()) == [2, None]
            resume.set()
            assert json.loads(await reader.readline()) == [1, 410, "application/json"]
            assert json.loads(await reader.readline()) == [1, None]
            assert requests == [SEAT.endpoint] * 2
    finally:
        writer.close()
        await writer.wait_closed()
        await task
