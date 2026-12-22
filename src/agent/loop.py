"""Tool-calling loop: Claude explores the warehouse through MCP tools and answers.

Each step is one Messages API call through BudgetedMessages (response cache, budget check,
ledger). Cost levers, all from CLAUDE.md:
- Haiku, low effort, low max_tokens, at most `max_agent_steps` calls;
- static tools + system prompt with a cache breakpoint, plus automatic caching of the
  growing conversation, so each step re-reads its prefix at 0.1x;
- only `agent_result_rows` rows of a result go to the model (the API returns them all);
- on the last allowed step tools are turned off (tool_choice none), so the model answers
  instead of running out of steps.

SQL leaves the model as a SqlPlan (strict tool input), is validated, then runs through the
server's guardrailed run_query. The answer is a FinalAnswer (output_config.format).
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import anyio
from anthropic.types import Message, ToolUseBlock
from opentelemetry import trace
from pydantic import ValidationError

from src.agent.backend import ToolBackend, ToolOutcome
from src.agent.prompts import FINAL_ANSWER_FORMAT, INPUT_MODELS, SYSTEM_PROMPT, TOOLS
from src.agent.schemas import (
    AgentError,
    AgentErrorCode,
    AgentResult,
    ChartSpec,
    FinalAnswer,
    SqlPlan,
)
from src.config import Settings
from src.costs import BudgetedMessages
from src.guardrails.injection import check_question
from src.guardrails.sql import GuardrailBlockedError, validate_sql
from src.warehouse.base import QueryResult

_tracer = trace.get_tracer(__name__)

# Errors the model cannot fix by rewriting its SQL: stop at once.
_FATAL: frozenset[str] = frozenset({"budget_exceeded", "warehouse_unavailable", "internal_error"})


class _Run:
    """What the loop has learned so far."""

    def __init__(self) -> None:
        self.steps = 0
        self.tool_calls = 0
        self.failed_queries = 0
        self.last_error: tuple[AgentErrorCode, str] | None = None
        self.sql = ""
        self.result: QueryResult | None = None


async def run_agent(
    question: str, backend: ToolBackend, llm: BudgetedMessages, settings: Settings
) -> AgentResult:
    question = question.strip()
    if not question or len(question) > settings.max_question_chars:
        raise AgentError(
            "no_answer", f"Question must have 1 to {settings.max_question_chars} chars."
        )
    with _tracer.start_as_current_span("agent.ask") as span:
        run = _Run()
        try:
            _check_injection(question)
            result = await _loop(question, backend, llm, settings, run)
        finally:
            span.set_attributes(
                {
                    "sql.model": settings.agent_model,
                    "sql.steps": run.steps,
                    "sql.tool_calls": run.tool_calls,
                    "sql.cost_usd": round(llm.tracker.run_cost, 8),
                }
            )
        return result


def _check_injection(question: str) -> None:
    try:
        check_question(question)
    except GuardrailBlockedError as e:
        raise AgentError("guardrail_blocked", str(e)) from None


async def _loop(
    question: str, backend: ToolBackend, llm: BudgetedMessages, settings: Settings, run: _Run
) -> AgentResult:
    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    for step in range(1, settings.max_agent_steps + 1):
        run.steps = step
        last_step = step == settings.max_agent_steps
        response = await anyio.to_thread.run_sync(
            partial(llm.create, **_request(messages, settings, allow_tools=not last_step))
        )
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "tool_use":
            tool_uses = [b for b in response.content if isinstance(b, ToolUseBlock)]
            results = await _run_tools(tool_uses, backend, settings, run)
            messages.append({"role": "user", "content": results})
            continue
        if response.stop_reason == "end_turn":
            return _finish(_final_answer(response), run, llm)
        raise AgentError("no_answer", f"The model stopped with {response.stop_reason!r}.")
    raise AgentError("step_limit", f"No answer within {settings.max_agent_steps} steps.")


def _request(
    messages: list[dict[str, Any]], settings: Settings, *, allow_tools: bool
) -> dict[str, Any]:
    return {
        "model": settings.agent_model,
        "max_tokens": settings.agent_max_tokens,
        "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        "tools": TOOLS,
        "tool_choice": {"type": "auto" if allow_tools else "none"},
        "output_config": {"effort": settings.agent_effort, "format": FINAL_ANSWER_FORMAT},
        "cache_control": {"type": "ephemeral"},  # caches the conversation so far
        "messages": messages,
    }


async def _run_tools(
    tool_uses: list[ToolUseBlock], backend: ToolBackend, settings: Settings, run: _Run
) -> list[dict[str, Any]]:
    """Run the calls of one turn concurrently; return their tool_result blocks in order."""
    results: list[dict[str, Any]] = [{} for _ in tool_uses]

    async def one(i: int, block: ToolUseBlock) -> None:
        results[i] = await _run_tool(block, backend, settings, run)

    async with anyio.create_task_group() as group:
        for i, block in enumerate(tool_uses):
            group.start_soon(one, i, block)
    _check_retries(run, settings)
    return results


async def _run_tool(
    block: ToolUseBlock, backend: ToolBackend, settings: Settings, run: _Run
) -> dict[str, Any]:
    run.tool_calls += 1
    model = INPUT_MODELS.get(block.name)
    if model is None:
        return _tool_result(block.id, {"code": "unknown_tool", "message": block.name}, error=True)
    try:
        arguments = model.model_validate(block.input)
    except ValidationError as e:
        return _tool_result(block.id, {"code": "invalid_input", "message": str(e)}, error=True)
    if isinstance(arguments, SqlPlan):
        outcome = await backend.call("run_query", {"sql": arguments.sql})
        return _tool_result(
            block.id, _record_query(arguments, outcome, settings, run), outcome.is_error
        )
    outcome = await backend.call(block.name, arguments.model_dump())
    return _tool_result(block.id, outcome.content, outcome.is_error)


def _record_query(
    plan: SqlPlan, outcome: ToolOutcome, settings: Settings, run: _Run
) -> dict[str, Any]:
    """Remember a successful result; return what the model sees (rows trimmed)."""
    if outcome.is_error:
        run.failed_queries += 1
        code = outcome.content.get("code", "internal_error")
        run.last_error = (code, str(outcome.content.get("message", "")))
        return outcome.content
    result = QueryResult.model_validate(outcome.content)
    run.sql, run.result = plan.sql, result
    shown = result.model_copy(update={"rows": result.rows[: settings.agent_result_rows]})
    view: dict[str, Any] = shown.model_dump()
    if result.row_count > settings.agent_result_rows:
        view["note"] = f"Showing {settings.agent_result_rows} of {result.row_count} rows."
    return view


def _check_retries(run: _Run, settings: Settings) -> None:
    if run.last_error is None:
        return
    code, message = run.last_error
    if code in _FATAL or run.failed_queries > settings.max_sql_retries:
        raise AgentError(code, message)


def _tool_result(tool_use_id: str, content: dict[str, Any], error: bool) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": json.dumps(content, ensure_ascii=False, separators=(",", ":")),
        "is_error": error,
    }


def _final_answer(response: Message) -> FinalAnswer:
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        return FinalAnswer.model_validate_json(text)
    except ValidationError:
        raise AgentError("no_answer", "The model's final answer was not valid JSON.") from None


def _finish(final: FinalAnswer, run: _Run, llm: BudgetedMessages) -> AgentResult:
    if (
        run.result is None
        and run.last_error is not None
        and run.last_error[0] == "guardrail_blocked"
    ):
        raise AgentError("guardrail_blocked", run.last_error[1])
    data = run.result.records() if run.result else []
    return AgentResult(
        answer=final.answer,
        sql=run.sql,
        data=data,
        chart_spec=_valid_chart(final.chart_spec, run.result),
        tables_used=_tables(run.sql, llm.tracker.settings),
        steps=run.steps,
        tool_calls=run.tool_calls,
        cost_usd=round(llm.tracker.run_cost, 8),
    )


def _valid_chart(chart: ChartSpec | None, result: QueryResult | None) -> ChartSpec | None:
    """Keep the chart only if both axes are columns of the result and y is numeric."""
    if chart is None or result is None or not result.rows:
        return None
    if chart.x not in result.columns or chart.y not in result.columns:
        return None
    y = result.columns.index(chart.y)
    numeric = all(
        isinstance(row[y], int | float) and not isinstance(row[y], bool)
        for row in result.rows
        if row[y] is not None
    )
    return chart if numeric else None


def _tables(sql: str, settings: Settings) -> list[str]:
    """Tables actually read, from the guardrail's parse (not the model's own list)."""
    if not sql:
        return []
    try:
        return validate_sql(
            sql,
            allowlist=settings.table_allowlist,
            dataset=settings.bigquery_dataset,
            max_rows=settings.max_rows,
            max_chars=settings.max_sql_chars,
        ).tables
    except GuardrailBlockedError:
        return []
