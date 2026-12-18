"""Contract of POST /ask (public: only new optional fields may be added)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from src.agent.schemas import ChartSpec
from src.config import get_settings
from src.warehouse.base import JsonScalar

__all__ = ["AskRequest", "AskResponse", "ChartSpec"]

_settings = get_settings()


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=_settings.max_question_chars)


class AskResponse(BaseModel):
    answer: str
    sql: str
    data: list[dict[str, JsonScalar]]
    chart_spec: ChartSpec | None
    tables_used: list[str]
