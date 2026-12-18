"""Structured outputs of the agent.

- SqlPlan: the input schema of the agent's `run_query` tool (strict): the SQL the model wants
  to run, the tables it reads and why. Validated before anything is sent to the MCP server.
- FinalAnswer: the model's last message (output_config.format): the answer in Portuguese and
  an optional chart over the columns of the last result.
- AgentResult: what the agent returns to the API (the /ask contract plus run statistics).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.warehouse.base import JsonScalar


class SqlPlan(BaseModel):
    sql: str = Field(description="One read-only SELECT in the BigQuery dialect, bare table names.")
    tables_used: list[str] = Field(description="Tables the SQL reads, from list_tables.")
    reasoning: str = Field(description="One or two sentences: why this SQL answers it.")


class ChartSpec(BaseModel):
    type: Literal["bar", "line"]
    x: str = Field(description="Column of the result for the x axis (categories or dates).")
    y: str = Field(description="Numeric column of the result for the y axis.")
    title: str


class FinalAnswer(BaseModel):
    answer: str = Field(description="Answer to the question, in Portuguese, citing numbers.")
    chart_spec: ChartSpec | None = Field(
        description="A chart of the last query result when it helps (trends, rankings), else null."
    )


class AgentResult(BaseModel):
    answer: str
    sql: str
    data: list[dict[str, JsonScalar]]
    chart_spec: ChartSpec | None
    tables_used: list[str]
    steps: int
    tool_calls: int
    cost_usd: float


AgentErrorCode = Literal[
    "guardrail_blocked",
    "query_failed",
    "step_limit",
    "no_answer",
    "budget_exceeded",
    "warehouse_unavailable",
    "query_too_expensive",
    "timeout",
    "internal_error",
]


class AgentError(RuntimeError):
    """The agent could not answer; `code` drives the API status."""

    def __init__(self, code: AgentErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: AgentErrorCode = code
