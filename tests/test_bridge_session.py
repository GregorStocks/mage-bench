"""Unit tests for BridgeSession wrapper."""

import json
import subprocess
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from tests.golden_helpers import BridgeSession, stop_client


def _mock_http_response(data: dict) -> MagicMock:
    """Create a mock HTTP response with the given JSON data."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(data).encode("utf-8")
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


class TestBridgeSession:
    @patch("urllib.request.urlopen")
    def test_initialize_sends_correct_rpc(self, mock_urlopen):
        response = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"protocolVersion": "2024-11-05"},
        }
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        result = bridge.initialize()

        assert result == {"protocolVersion": "2024-11-05"}
        # Verify the request was sent correctly
        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        body = json.loads(req.data.decode("utf-8"))
        assert body["method"] == "initialize"
        assert body["id"] == 1

    @patch("urllib.request.urlopen")
    def test_call_tool_returns_text(self, mock_urlopen):
        tool_result = {
            "content": [{"type": "text", "text": '{"game_seq":5}'}],
            "isError": False,
        }
        response = {"jsonrpc": "2.0", "id": 1, "result": tool_result}
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        text = bridge.call_tool("get_game_state", {})

        assert text == '{"game_seq":5}'

    @patch("urllib.request.urlopen")
    def test_list_tools_returns_names(self, mock_urlopen):
        tools_result = {"tools": [{"name": "pass_priority"}, {"name": "get_game_state"}]}
        response = {"jsonrpc": "2.0", "id": 1, "result": tools_result}
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        names = bridge.list_tools()

        assert names == ["pass_priority", "get_game_state"]

    @patch("urllib.request.urlopen")
    def test_list_tool_defs_returns_raw_metadata(self, mock_urlopen):
        tools_result = {
            "tools": [
                {
                    "name": "pass_priority",
                    "description": "Pass until the next decision",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"until": {"type": "string"}},
                    },
                }
            ]
        }
        response = {"jsonrpc": "2.0", "id": 1, "result": tools_result}
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        tool_defs = bridge.list_tool_defs()

        assert tool_defs == tools_result["tools"]

    @patch("urllib.request.urlopen")
    def test_call_tool_uses_explicit_timeout(self, mock_urlopen):
        tool_result = {
            "content": [{"type": "text", "text": '{"success":true}'}],
            "isError": False,
        }
        response = {"jsonrpc": "2.0", "id": 1, "result": tool_result}
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        bridge.call_tool("concede", {}, timeout=20)

        assert mock_urlopen.call_args.kwargs["timeout"] == 20

    @patch("urllib.request.urlopen")
    def test_rpc_error_raises(self, mock_urlopen):
        response = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32603, "message": "boom"},
        }
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        with pytest.raises(RuntimeError, match="boom"):
            bridge.call_tool("bad_tool", {})

    @patch("urllib.request.urlopen")
    def test_sequential_ids_increment(self, mock_urlopen):
        responses = [
            _mock_http_response({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05"}}),
            _mock_http_response(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"content": [{"type": "text", "text": "ok"}]},
                }
            ),
        ]
        mock_urlopen.side_effect = responses

        bridge = BridgeSession("http://localhost:9999/mcp")
        bridge.initialize()
        bridge.call_tool("pass_priority", {})

        # Verify sequential IDs in requests
        calls = mock_urlopen.call_args_list
        assert len(calls) == 2
        req1 = json.loads(calls[0][0][0].data.decode("utf-8"))
        req2 = json.loads(calls[1][0][0].data.decode("utf-8"))
        assert req1["id"] == 1
        assert req2["id"] == 2

    @patch("urllib.request.urlopen")
    def test_http_error_raises(self, mock_urlopen):
        """Bridge detects when the HTTP request fails."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        bridge = BridgeSession("http://localhost:9999/mcp")
        with pytest.raises(RuntimeError, match="Connection refused"):
            bridge.call_tool("pass_priority", {})


def test_teardown_closes_lifetime_pipe_and_reaps_client():
    proc = MagicMock()
    proc.wait.return_value = 0
    stop_client(proc, timeout=5)
    proc.stdin.close.assert_called_once()
    proc.wait.assert_called_once_with(timeout=5)


def test_client_crash_is_a_teardown_failure():
    proc = MagicMock(pid=123)
    proc.wait.return_value = 1
    with pytest.raises(AssertionError, match="Client 123 exited with status 1"):
        stop_client(proc, timeout=5)


@patch("tests.golden_helpers.kill_tree")
def test_hung_client_is_killed_and_timeout_is_reported(kill_tree):
    proc = MagicMock(pid=456)
    proc.wait.side_effect = subprocess.TimeoutExpired("java", 5)
    with pytest.raises(subprocess.TimeoutExpired):
        stop_client(proc, timeout=5)
    kill_tree.assert_called_once_with(456)
