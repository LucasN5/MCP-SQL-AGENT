"""The agent's side of MCP: calls the server's tools through the SDK client.

The client is the official `mcp.Client`, connected to a streamable HTTP URL (MCP_URL) or to
the server built in-process. Either way the call is the MCP protocol, and the SDK injects
the current trace (`_meta.traceparent`), so tool spans land inside the agent's trace.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from mcp import Client
from mcp_types import TextContent
from pydantic import BaseModel

from src.config import Settings
from src.costs import CostTracker
from src.mcp_server.server import build_server
from src.mcp_server.tools import ToolService


class ToolOutcome(BaseModel):
    """Structured content of one tool call; on error, {"code", "message"}."""

    is_error: bool
    content: dict[str, Any]


class ToolBackend(Protocol):
    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome: ...


class McpToolBackend:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        result = await self._client.call_tool(name, arguments)
        content = result.structured_content
        if content is None:  # a server without structured output: wrap its text
            text = "".join(b.text for b in result.content if isinstance(b, TextContent))
            content = {"code": "internal_error", "message": text} if result.is_error else {}
        return ToolOutcome(is_error=bool(result.is_error), content=content)


def mcp_client(settings: Settings, tracker: CostTracker | None = None) -> Client:
    """Client for MCP_URL, or for the server built in this process when it is unset."""
    if settings.mcp_url:
        return Client(settings.mcp_url)
    return Client(build_server(ToolService(settings, tracker=tracker)))


@asynccontextmanager
async def connect(settings: Settings) -> AsyncIterator[McpToolBackend]:
    async with mcp_client(settings) as client:
        yield McpToolBackend(client)
