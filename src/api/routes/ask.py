"""POST /ask: the agent answers a business question with SQL, data and a chart.

Status codes (same as project 1 where the concept is the same):
- 429 budget exceeded (LLM or the month's BigQuery bytes);
- 503 rate limited by the Anthropic API, with Retry-After; also warehouse unavailable;
- 400 refused by a guardrail, or a query too expensive to run;
- 504 query timeout; 422 the agent could not answer; 500 unexpected.
"""

from __future__ import annotations

from typing import Annotated, Protocol

import anthropic
from fastapi import APIRouter, Depends, HTTPException, Request

from src.agent.schemas import AgentError, AgentErrorCode, AgentResult
from src.api.schemas import AskRequest, AskResponse
from src.costs import BudgetExceededError

router = APIRouter()

RETRY_AFTER_DEFAULT_S = "60"

_STATUS: dict[AgentErrorCode, int] = {
    "budget_exceeded": 429,
    "guardrail_blocked": 400,
    "query_too_expensive": 400,
    "warehouse_unavailable": 503,
    "timeout": 504,
    "query_failed": 422,
    "step_limit": 422,
    "no_answer": 422,
    "internal_error": 500,
}


class AskService(Protocol):
    async def ask(self, question: str) -> AgentResult: ...


def get_service(request: Request) -> AskService:
    service: AskService = request.app.state.ask_service
    return service


@router.post("/ask")
async def ask(
    body: AskRequest, service: Annotated[AskService, Depends(get_service)]
) -> AskResponse:
    try:
        result = await service.ask(body.question)
    except BudgetExceededError as e:
        raise HTTPException(status_code=429, detail=str(e)) from e
    except anthropic.RateLimitError as e:
        retry_after = e.response.headers.get("retry-after", RETRY_AFTER_DEFAULT_S)
        raise HTTPException(
            status_code=503, detail="LLM rate limited", headers={"Retry-After": retry_after}
        ) from e
    except AgentError as e:
        detail = {"code": e.code, "message": str(e)}
        raise HTTPException(status_code=_STATUS[e.code], detail=detail) from e
    return AskResponse.model_validate(result.model_dump())
