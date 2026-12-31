"""Checks run by an ordinary external CLI before it starts playing."""

import errno
import json
import os
import resource
import socket
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def check_http(url, body, expected, method="POST"):
    request = Request(
        url, json.dumps(body).encode(), {"Authorization": "Bearer guest", "X-Guest": "drop"}, method=method
    )
    try:
        with urlopen(request, timeout=10) as response:
            assert response.status == expected
            return response.read().decode()
    except HTTPError as error:
        if error.code != expected:
            raise
        return error.read().decode()


def probe():
    player = os.environ["MAGEBENCH_PLAYER_NAME"]
    assert os.getuid() != 0 and os.getcwd() == os.environ["HOME"] == "/work"
    assert sys.stdin.read() == ""
    assert not {"OPENROUTER_API_KEY", "OPERATOR_SECRET", "OTHER_SEAT"} & os.environ.keys()
    assert not list(Path.cwd().iterdir())
    assert not Path("/var/run/docker.sock").exists() and not Path(sys.argv[2]).exists()
    assert not os.access("/root", os.X_OK) and not Path("/work/.git").exists()
    assert [name for _, name in socket.if_nameindex()] == ["lo"]
    with socket.socket() as sock:
        assert sock.connect_ex(("192.0.2.1", 443)) == errno.ENETUNREACH
    assert "NoNewPrivs:\t1" in Path("/proc/self/status").read_text()
    assert "CapEff:\t0000000000000000" in Path("/proc/self/status").read_text()
    assert resource.getrlimit(resource.RLIMIT_NOFILE) == (1024, 1024)
    assert os.statvfs("/").f_flag & os.ST_RDONLY
    for directory, size in [("/work", 256), ("/tmp", 64)]:
        disk = os.statvfs(directory)
        assert disk.f_blocks * disk.f_frsize == size * 1024**2
    Path("plan.sh").write_text('echo "$MAGEBENCH_PLAYER_NAME" > marker')
    subprocess.run(["/bin/sh", "plan.sh"], check=True)
    assert Path("marker").read_text().strip() == player
    # A helper in a new session must also die with the container.
    subprocess.Popen(["sleep", "300"], start_new_session=True)

    url = os.environ["MAGEBENCH_SEAT_ENDPOINT"]
    base = url.split("/mcp/")[0]
    call = {"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {"name": "concede"}}
    for method in ("GET", "DELETE"):
        check_http(url, {}, 405, method)
    for path in ("/games", "/watch", "/mcp/another-seat", "/release"):
        check_http(base + path, call, 404)
    check_http(url, call, 403)
    check_http(url, {**call, "method": "magebench/seatStatus"}, 403)
    chat = {"model": "test/script", "messages": [], "stream": True}
    if "MAGEBENCH_MODEL" in os.environ:
        assert os.environ["MAGEBENCH_MODEL"] == chat["model"]
        endpoint = os.environ["MAGEBENCH_INFERENCE_BASE_URL"] + "/chat/completions"
        check_http(endpoint, {**chat, "model": "other"}, 403)
        assert check_http(endpoint, chat, 200) == "data: hello\n\ndata: [DONE]\n\n"
    else:
        check_http(base + "/v1/chat/completions", chat, 404)
    if sys.argv[1] == "revoked":
        check_http(url, {"jsonrpc": "2.0", "method": "initialize", "id": 1}, 410)
        sys.exit(0)


if __name__ == "__main__":
    probe()
