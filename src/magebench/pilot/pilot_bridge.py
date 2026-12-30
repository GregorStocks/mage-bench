"""Bridge-facing helpers used by the pilot loop."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from logging import Logger
from pathlib import Path

from mcp import ClientSession
from mcp.types import CallToolResult, RequestParamsMeta, TextContent, Tool

from magebench.game.game_log import GameLogWriter


class _DecisionMeta(RequestParamsMeta, total=False):
    reset_card_references: bool
    response_seq: int
    model_call_id: str


class ToolExecutionError(RuntimeError):
    """Raised when an MCP tool call fails or returns malformed content."""


@dataclass(frozen=True)
class ToolResult:
    """Keep the bridge's player text separate from the data used for control and export."""

    text: str
    data: dict

    @classmethod
    def from_mcp(cls, name: str, result: CallToolResult) -> "ToolResult":
        if len(result.content) != 1 or not isinstance(result.content[0], TextContent):
            raise ToolExecutionError(f"MCP tool {name} must return one text block")
        text = result.content[0].text
        if result.is_error:
            raise ToolExecutionError(f"MCP tool {name} failed: {text}")
        if result.structured_content is None:
            raise ToolExecutionError(f"MCP tool {name} returned no structuredContent")
        return cls(text, result.structured_content)

    def log_json(self) -> str:
        return json.dumps(self.data, separators=(",", ":"), ensure_ascii=False)


def mcp_tools_to_openai(mcp_tools: Sequence[Tool], allowed_tools: set[str] | None = None) -> list[dict]:
    """Convert MCP tool definitions to OpenAI function calling format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema or {"type": "object", "properties": {}},
            },
        }
        for tool in mcp_tools
        if allowed_tools is None or tool.name in allowed_tools
    ]


async def execute_tool(
    session: ClientSession,
    name: str,
    arguments: dict,
    *,
    reset_card_references: bool = False,
    model_call: tuple[int, str] | None = None,
) -> ToolResult:
    """Keep correlation and conversation resets out of the model's game arguments."""
    meta = _DecisionMeta()
    if reset_card_references:
        meta["reset_card_references"] = True
    if model_call is not None:
        meta["response_seq"], meta["model_call_id"] = model_call
    try:
        if meta:
            result = await session.call_tool(name, arguments, meta=meta)
        else:
            result = await session.call_tool(name, arguments)
    except Exception as exc:
        raise ToolExecutionError(f"MCP tool {name} failed: {exc}") from exc
    if not isinstance(result, CallToolResult):
        raise ToolExecutionError(f"MCP tool {name} returned an incomplete result")
    return ToolResult.from_mcp(name, result)


def _tool_execution_error_result(error: ToolExecutionError, game_seq: int | None) -> str:
    """Build a structured tool_call payload for fatal MCP execution failures."""
    result: dict[str, object] = {
        "success": False,
        "error": str(error),
        "error_code": "tool_execution_error",
        "retryable": False,
    }
    if game_seq is not None:
        result["game_seq"] = game_seq
    return json.dumps(result, separators=(",", ":"))


def _record_tool_execution_failure(
    error: ToolExecutionError,
    username: str,
    game_dir: Path | None,
    game_log: GameLogWriter | None,
    *,
    logger: Logger,
    log_error_fn: Callable[[Logger, Path | None, str, str], None],
) -> None:
    """Persist fatal MCP tool failures so exports don't look falsely clean."""
    error_str = str(error)
    if game_log:
        game_log.emit("llm_error", error_type=type(error).__name__, error_message=error_str[:500])
    log_error_fn(logger, game_dir, username, f"[pilot] Fatal tool error: {error_str}")
