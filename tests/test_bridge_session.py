"""Unit tests for BridgeSession wrapper."""

import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from tests.golden_helpers import BridgeSession


def _mock_http_response(data: dict) -> MagicMock:
    """Create a mock HTTP response with the given JSON data."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(data).encode("utf-8")
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


class TestBridgeSession:
    @patch("urllib.request.urlopen")
    def test_call_tool_keeps_text_and_structured_content(self, mock_urlopen):
        tool_result = {
            "content": [{"type": "text", "text": "## Decision"}],
            "structuredContent": {"game_seq": 5},
            "isError": False,
        }
        response = {"jsonrpc": "2.0", "id": 1, "result": tool_result}
        mock_urlopen.return_value = _mock_http_response(response)

        bridge = BridgeSession("http://localhost:9999/mcp")
        result = bridge.execute_tool("get_action_choices", {}, meta={"reset_card_references": True})

        assert result.text == "## Decision"
        assert result.data == {"game_seq": 5}
        assert json.loads(mock_urlopen.call_args.args[0].data)["params"]["_meta"] == {"reset_card_references": True}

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
        assert json.loads(mock_urlopen.call_args.args[0].data)["method"] == "tools/list"

    @patch("urllib.request.urlopen")
    def test_call_tool_uses_explicit_timeout(self, mock_urlopen):
        tool_result = {
            "content": [{"type": "text", "text": '{"success":true}'}],
            "structuredContent": {"success": True},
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
            _mock_http_response({"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}),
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
        bridge.list_tool_defs()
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
