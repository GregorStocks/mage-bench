"""Private stdio transport for the Codex game server. Runs under python -I."""

import json
import os
import re
import socket
import sys
from http.client import HTTPConnection
from urllib.parse import urlsplit


def main() -> None:
    endpoint = os.environ.pop("MAGEBENCH_SEAT_ENDPOINT")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/mcp/[a-zA-Z0-9-]+", endpoint):
        raise ValueError("Expected a local game endpoint")
    url = urlsplit(endpoint)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as links:
        links.settimeout(10)
        forward(url.port, url.path, links)


def forward(port: int | None, path: str, links: socket.socket) -> None:
    # Serialize moves. A blocked pass can outlast the opponent's entire clock.
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "initialize":
            links.bind("game.sock")
        if request["method"] not in {"initialize", "notifications/initialized", "tools/list", "tools/call"}:
            # Codex probes server/discover before starting an MCP session.
            error = {"code": -32601, "message": "Method not found"}
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": error}), flush=True)
            continue
        if request["method"] == "tools/call":
            # The app-server event and MCP request travel on separate streams. Match both
            # streams before forwarding only the two private trace references.
            seq, tool, arguments = json.loads(links.recv(1024 * 1024))
            params = request["params"]
            if tool != params["name"] or arguments != params["arguments"]:
                raise ValueError("Codex event and game call disagree")
            params["_meta"] = {"response_seq": seq, "model_call_id": params["_meta"]["callId"]}
        connection = HTTPConnection("127.0.0.1", port, timeout=None)
        try:
            connection.request("POST", path, json.dumps(request), {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status == 202 and "id" not in request:
                    continue
                if response.status != 200:
                    # The controller owns the outcome. Stop Codex before it can
                    # send another request with a failed or invented tool result.
                    links.sendto(str(response.status).encode(), "runner.sock")
                    sys.stdin.read()
                    return
                reply = json.load(response)
                # Codex prefers structuredContent, which omits the bridge's rendered choices.
                if request["method"] == "tools/call" and "result" in reply:
                    result = reply["result"]
                    if result["structuredContent"].get("action_pending") is True:
                        del result["structuredContent"]
                print(json.dumps(reply), flush=True)
        finally:
            connection.close()


if __name__ == "__main__":
    main()
