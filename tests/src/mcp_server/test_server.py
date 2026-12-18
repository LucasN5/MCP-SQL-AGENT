"""The MCP server end to end, through the SDK's in-memory client (real protocol, no network)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from mcp import Client
from mcp_types import CallToolResult, RequestParamsMeta, TextContent
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.config import Settings
from src.guardrails.pii import MASK
from src.mcp_server.server import build_server
from src.mcp_server.tools import ErrorCode, ToolService
from src.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.anyio

TOOLS = {"list_tables", "describe_table", "run_query", "get_business_glossary"}
ERROR_CODES = set(get_args(ErrorCode))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def server_client(settings: Settings) -> Client:
    service = ToolService(settings, warehouse=DuckDBWarehouse(settings))
    return Client(build_server(service), raise_exceptions=True)


async def _call(client: Client, tool: str, **arguments: Any) -> CallToolResult:
    async with client:
        return await client.call_tool(tool, arguments)


def _structured(result: CallToolResult) -> dict[str, Any]:
    content: dict[str, Any] | None = result.structured_content
    assert content is not None
    return content


async def test_tools_are_the_public_contract(server_client: Client) -> None:
    async with server_client as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == TOOLS
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint
        assert tool.output_schema is not None
    query_fields = tools["run_query"].output_schema["properties"]  # type: ignore[index]
    assert set(query_fields) == {"columns", "rows", "row_count", "bytes_processed", "truncated"}
    assert tools["run_query"].input_schema["required"] == ["sql"]


async def test_list_tables(server_client: Client) -> None:
    result = await _call(server_client, "list_tables")
    assert not result.is_error
    names = [t["name"] for t in _structured(result)["result"]]
    assert "orders" in names


async def test_describe_table_masks_pii(server_client: Client) -> None:
    result = await _call(server_client, "describe_table", table="users")
    schema = _structured(result)
    assert {"name": "email", "type": "STRING", "description": ""} in schema["columns"]
    assert all(row["email"] == MASK for row in schema["sample_rows"])


async def test_run_query(server_client: Client) -> None:
    result = await _call(server_client, "run_query", sql="SELECT COUNT(*) AS n FROM orders")
    data = _structured(result)
    assert data["columns"] == ["n"] and data["row_count"] == 1
    text = result.content[0]
    assert isinstance(text, TextContent) and '"columns"' in text.text


async def test_blocked_query_is_a_structured_error(server_client: Client) -> None:
    result = await _call(server_client, "run_query", sql="DROP TABLE orders")
    assert result.is_error
    error = _structured(result)
    assert error["code"] == "guardrail_blocked"
    assert set(error) == {"code", "message"}
    text = result.content[0]
    assert isinstance(text, TextContent) and "Traceback" not in text.text


async def test_glossary_hit_and_miss(server_client: Client) -> None:
    async with server_client as client:
        hit = await client.call_tool("get_business_glossary", {"term": "ticket medio"})
        miss = await client.call_tool("get_business_glossary", {"term": "xyz"})
    assert _structured(hit)["result"]["term"] == "ticket médio"
    assert _structured(miss) == {"result": None}


async def test_contract_error_codes_are_documented() -> None:
    from src.mcp_server.server import INSTRUCTIONS

    assert {
        "budget_exceeded",
        "guardrail_blocked",
        "query_too_expensive",
        "timeout",
        "warehouse_unavailable",
        "query_failed",
        "internal_error",
    } == ERROR_CODES
    assert all(code in INSTRUCTIONS for code in ERROR_CODES)


async def test_tool_span_continues_the_callers_trace(
    server_client: Client, spans: InMemorySpanExporter
) -> None:
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    traceparent = f"00-{trace_id}-b7ad6b7169203331-01"
    async with server_client as client:
        meta = RequestParamsMeta(traceparent=traceparent)  # type: ignore[typeddict-unknown-key]
        await client.call_tool("list_tables", {}, meta=meta)
    tool_spans = [s for s in spans.get_finished_spans() if s.name == "tool list_tables"]
    assert len(tool_spans) == 1
    assert format(tool_spans[0].context.trace_id, "032x") == trace_id
