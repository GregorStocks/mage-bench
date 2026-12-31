"""Standalone Python entrypoint sent to the sandbox. Only uses the image's standard library.

The CLI sees loopback HTTP and a write-only trace pipe. Docker's attached
stdin/stdout carry JSON lines to the host. All authority lives on the host.
"""

import itertools
import json
import os
import queue
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ids = itertools.count()
_pending: dict[int, queue.Queue] = {}
_output = threading.Lock()
_game_path = "/mcp/" + uuid.uuid4().hex


def _send(frame: dict) -> None:
    with _output:
        sys.stdout.write(json.dumps(frame, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def _receive() -> None:
    # A separate file object lets the interpreter shut down while this
    # daemon thread is blocked. A disconnected controller ends the seat.
    with os.fdopen(os.dup(0), encoding="utf-8") as replies:
        for line in replies:
            seq, *fields = json.loads(line)
            _pending[seq].put(fields)
            if fields == [None]:
                del _pending[seq]
    os._exit(1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        # Keep request URLs and other transport data out of the CLI log.
        pass

    def _post_only(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "POST")
        self.end_headers()

    def do_GET(self) -> None:
        # Match the Java transport when MCP clients probe for a server stream.
        self._post_only()

    def do_DELETE(self) -> None:
        self._post_only()

    def do_POST(self) -> None:
        if self.path == _game_path:
            route = "mcp"
        elif self.path == "/v1/chat/completions" and "MAGEBENCH_MODEL" in os.environ:
            route = "chat"
        else:
            self.send_error(404)
            return
        length = self.headers.get("Content-Length")
        if "Transfer-Encoding" in self.headers or length is None or not length.isdecimal():
            self.send_error(400)
            return
        if int(length) > 8 * 1024 * 1024:
            self.send_error(413)
            return
        try:
            body = json.loads(self.rfile.read(int(length)))
        except ValueError:
            self.send_error(400)
            return
        seq = next(_ids)
        replies: queue.Queue = queue.Queue()
        _pending[seq] = replies
        _send({"id": seq, "route": route, "body": body})
        status, content_type = replies.get()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        # HTTP/1.0 ends each response at EOF, including streamed completions.
        while True:
            (chunk,) = replies.get()
            if chunk is None:
                return
            self.wfile.write(chunk.encode("utf-8"))


def _trace(fd: int) -> None:
    with os.fdopen(fd, encoding="utf-8") as stream:
        for line in stream:
            _send({"trace": line})


def _worker_failed(args: threading.ExceptHookArgs) -> None:
    # A failed decoder must fail the seat, even when the CLI itself exits zero.
    threading.__excepthook__(args)
    os._exit(1)


def main() -> int:
    threading.excepthook = _worker_failed
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    os.environ["MAGEBENCH_SEAT_ENDPOINT"] = base + _game_path
    if "MAGEBENCH_MODEL" in os.environ:
        os.environ["MAGEBENCH_INFERENCE_BASE_URL"] = base + "/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=_receive, daemon=True).start()
    read_fd, write_fd = os.pipe()
    os.environ["MAGEBENCH_TRACE_FD"] = str(write_fd)
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=sys.stderr, pass_fds=(write_fd,))
    os.close(write_fd)
    trace = threading.Thread(target=_trace, args=(read_fd,), daemon=True)
    trace.start()
    status = child.wait()
    trace.join(timeout=3)
    if trace.is_alive():
        raise RuntimeError("A child tool kept the agent trace pipe open")
    return status


if __name__ == "__main__":
    sys.exit(main())
