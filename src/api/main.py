"""FastAPI app. Run: uv run uvicorn src.api.main:app --reload --port 8003"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from src.agent.backend import McpToolBackend, mcp_client
from src.agent.loop import run_agent
from src.agent.schemas import AgentResult
from src.api.routes.ask import router as ask_router
from src.api.routes.health import router as health_router
from src.config import Settings, get_settings
from src.costs import BudgetedMessages, CostTracker, make_anthropic_client
from src.llm_cache import make_llm_cache
from src.tracing import setup_tracing


class SqlAgentService:
    """Agent over one long-lived MCP session. Each request is one budgeted run ("api")."""

    def __init__(self, settings: Settings, backend: McpToolBackend) -> None:
        self._settings = settings
        self._backend = backend
        self._anthropic = make_anthropic_client(settings)
        self._cache = make_llm_cache(settings)

    async def ask(self, question: str) -> AgentResult:
        tracker = CostTracker("api", self._settings)
        llm = BudgetedMessages(self._anthropic, tracker, self._cache)
        return await run_agent(question, self._backend, llm, self._settings)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        if not hasattr(app.state, "ask_service"):  # tests inject a fake service
            settings = get_settings()
            client = await stack.enter_async_context(mcp_client(settings))
            app.state.ask_service = SqlAgentService(settings, McpToolBackend(client))
        yield


app = FastAPI(title="mcp-sql-agent", lifespan=lifespan)
app.include_router(ask_router)
app.include_router(health_router)
setup_tracing(app, get_settings())
