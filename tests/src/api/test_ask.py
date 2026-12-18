"""POST /ask and GET /health with a fake agent service (no LLM, no network)."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from src.agent.schemas import AgentError, AgentErrorCode, AgentResult, ChartSpec
from src.api.main import app
from src.costs import BudgetExceededError

RESULT = AgentResult(
    answer="Foram 2518 pedidos.",
    sql="SELECT COUNT(*) AS n FROM orders",
    data=[{"n": 2518}],
    chart_spec=ChartSpec(type="bar", x="status", y="n", title="t"),
    tables_used=["orders"],
    steps=2,
    tool_calls=1,
    cost_usd=0.001,
)


ClientFactory = Callable[[AgentResult | Exception], TestClient]


class FakeService:
    def __init__(self, outcome: AgentResult | Exception) -> None:
        self.outcome = outcome
        self.questions: list[str] = []

    async def ask(self, question: str) -> AgentResult:
        self.questions.append(question)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def client_for() -> Iterator[ClientFactory]:
    def make(outcome: AgentResult | Exception) -> TestClient:
        app.state.ask_service = FakeService(outcome)
        return TestClient(app)

    yield make
    del app.state.ask_service


def _rate_limit_error() -> anthropic.RateLimitError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(429, headers={"retry-after": "17"}, request=request)
    return anthropic.RateLimitError("rate limited", response=response, body=None)


def test_health(client_for: ClientFactory) -> None:
    with client_for(RESULT) as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_ask_returns_the_contract(client_for: ClientFactory) -> None:
    with client_for(RESULT) as client:
        response = client.post("/ask", json={"question": "Quantos pedidos?"})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"answer", "sql", "data", "chart_spec", "tables_used"}
    assert body["data"] == [{"n": 2518}]
    assert body["chart_spec"]["type"] == "bar"


@pytest.mark.parametrize("question", ["", "x" * 5000])
def test_question_is_validated(client_for: ClientFactory, question: str) -> None:
    with client_for(RESULT) as client:
        assert client.post("/ask", json={"question": question}).status_code == 422


def test_budget_exceeded_is_429(client_for: ClientFactory) -> None:
    with client_for(BudgetExceededError("limit")) as client:
        assert client.post("/ask", json={"question": "q"}).status_code == 429


def test_rate_limit_is_503_with_retry_after(client_for: ClientFactory) -> None:
    with client_for(_rate_limit_error()) as client:
        response = client.post("/ask", json={"question": "q"})
    assert response.status_code == 503
    assert response.headers["retry-after"] == "17"


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("guardrail_blocked", 400),
        ("query_too_expensive", 400),
        ("budget_exceeded", 429),
        ("warehouse_unavailable", 503),
        ("timeout", 504),
        ("step_limit", 422),
        ("no_answer", 422),
        ("query_failed", 422),
        ("internal_error", 500),
    ],
)
def test_agent_errors_map_to_status(
    client_for: ClientFactory, code: AgentErrorCode, status: int
) -> None:
    with client_for(AgentError(code, "msg")) as client:
        response = client.post("/ask", json={"question": "q"})
    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "message": "msg"}
