"""Run the MCP server over stdio: `uv run python -m src.mcp_server`.

stdout carries the MCP protocol, so logs go to stderr. The HTTP transport (port 8002)
arrives in phase 5.
"""

from __future__ import annotations

import logging
import sys

from src.config import get_settings
from src.mcp_server.server import build_server
from src.mcp_server.tools import ToolService
from src.tracing import install_tracer_provider


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    settings = get_settings()
    install_tracer_provider(settings)
    build_server(ToolService(settings)).run("stdio")


if __name__ == "__main__":
    main()
