"""Private stdio transport for trusted CLI seats. Runs under python -I."""

import json
import os
import re
import select
import socket
import sys
from collections.abc import Iterator
from http.client import HTTPConnection
from urllib.parse import urlsplit


class SeatRevokedError(Exception):
    """The service closed the seat while the player was thinking."""


def seat_events(stdout: int, links: socket.socket) -> Iterator[str]:
    # Read unbuffered chunks so a partial JSON line cannot hide revocation.
    buffer = bytearray()
    while True:
        ready, _, _ = select.select([stdout, links.fileno()], [], [])
        if links.fileno() in ready:
            status = int(links.recv(64))
            if status == 410:
                raise SeatRevokedError
            raise RuntimeError(f"Game service returned HTTP {status}")
        chunk = os.read(stdout, 65536)
        if not chunk:
            if buffer:
                raise ValueError("Truncated seat event")
            return
        buffer.extend(chunk)
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            yield line.decode()


def main() -> None:
    endpoint = os.environ.pop("MAGEBENCH_SEAT_ENDPOINT")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/mcp/[a-zA-Z0-9-]+", endpoint):
        raise ValueError("Expected a local game endpoint")
    url = urlsplit(endpoint)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links:
        links.settimeout(10)
        client = {(): "codex", ("--antigravity",): "antigravity", ("--claude",): "claude"}[tuple(sys.argv[1:])]
        if client != "codex":
            os.chdir("/link")
        forward(url.port, url.path, links, client=client)


def forward(port: int | None, path: str, links: socket.socket, *, client: str) -> None:
    # Serialize moves. A blocked pass can outlast the opponent's entire clock.
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "initialize":
            links.bind("game.sock")
        if request["method"] not in {"initialize", "notifications/initialized", "tools/list", "tools/call"}:
            if "id" not in request and request["method"].startswith("notifications/"):
                continue
            # Codex probes server/discover before starting an MCP session.
            error = {"code": -32601, "message": "Method not found"}
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": error}), flush=True)
            continue
        if request["method"] == "tools/call":
            # The app-server event and MCP request travel on separate streams. Match both
            # streams before forwarding only the two private trace references.
            params = request["params"]
            meta = params["_meta"]
            link = json.loads(links.recv(1024 * 1024))
            if client == "antigravity":
                seq, tool, arguments, session, call_id = link
                if meta["antigravity.google/conversation_id"] != session:
                    raise ValueError("Antigravity MCP call does not match the conversation")
            elif client == "claude":
                seq, tool, arguments, call_id = link
                if meta["claudecode/toolUseId"] != call_id:
                    raise ValueError("Claude MCP call does not match the tool use")
            else:
                seq, tool, arguments = link
                call_id = meta["callId"]
            if tool != params["name"] or arguments != params["arguments"]:
                raise ValueError("CLI event and game call disagree")
            params["_meta"] = {"response_seq": seq, "model_call_id": call_id}
        connection = HTTPConnection("127.0.0.1", port, timeout=None)
        try:
            connection.request("POST", path, json.dumps(request), {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status == 202 and "id" not in request:
                    continue
                if response.status != 200:
                    # The controller owns the outcome. Stop the CLI before it can
                    # send another request with a failed or invented tool result.
                    links.sendto(str(response.status).encode(), "runner.sock")
                    sys.stdin.read()
                    return
                reply = json.load(response)
                # Codex prefers structuredContent, which omits the bridge's rendered choices.
                if request["method"] == "tools/call" and "result" in reply:
                    result = reply["result"]
                    state = result["structuredContent"]
                    if client != "codex" and (state.get("game_over") is True or state.get("player_dead") is True):
                        # The CLI only returns rendered text in its tool event.
                        with open("finished", "x"):
                            pass
                    if client != "codex" or state.get("action_pending") is True:
                        del result["structuredContent"]
                print(json.dumps(reply), flush=True)
        finally:
            connection.close()


if __name__ == "__main__":
    main()
