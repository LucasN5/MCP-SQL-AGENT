"""Evals of the agent over the golden dataset (evals/golden.jsonl).

    uv run python -m evals.run --warehouse duckdb --sample 5

Calls the real LLM, inside the budgets of src/costs.py; answers already in the response cache
are free (--no-cache pays for them again). The reference SQL goes through the same guardrailed
run_query as the agent's, so both sides get the same row limit and PII masking.

Each run writes one JSON file to evals/results/. If the budget or the API stops the run, the
questions already answered are saved and the exit code is 1.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Any

import anthropic
import anyio
from anthropic.types import Message
from pydantic import BaseModel

from evals.compare import Match, compare, is_ordered
from evals.guardrails import GuardrailMetrics, measure
from src.agent.backend import McpToolBackend, ToolBackend, ToolOutcome, mcp_client
from src.agent.loop import run_agent
from src.agent.schemas import AgentError
from src.config import Settings, get_settings
from src.costs import (
    BudgetedMessages,
    BudgetExceededError,
    ClientLike,
    CostTracker,
    compute_cost,
    make_anthropic_client,
)
from src.llm_cache import LlmCache, make_llm_cache
from src.warehouse.base import QueryResult

# Not the agent's fault: stop the run instead of counting a wrong answer.
_INFRASTRUCTURE = frozenset({"budget_exceeded", "warehouse_unavailable", "internal_error"})


class GoldenItem(BaseModel):
    question: str
    reference_sql: str
    type: str


class QuestionResult(BaseModel):
    question: str
    type: str
    match: Match
    error: str | None  # AgentError code, when the agent gave no answer
    sql: str
    tool_calls: int
    llm_calls: int
    cache_hits: int  # LLM calls served from the response cache
    latency_s: float
    cost_usd: float  # price of the calls, including the cached ones (paid in an earlier run)


class Metrics(BaseModel):
    questions: int
    execution_accuracy: float
    # Also accepts results with columns beyond the reference's.
    execution_accuracy_extra_columns: float
    accuracy_by_type: dict[str, float]
    avg_tool_calls: float
    avg_latency_s: float | None  # only questions answered without the response cache
    avg_cost_usd: float


class EvalRun(BaseModel):
    timestamp: str
    run_id: str
    model: str
    effort: str
    warehouse: str
    golden_size: int
    paid_usd: float  # what this run added to the ledger
    stopped: str | None  # why the run ended early, if it did
    metrics: Metrics | None
    guardrails: GuardrailMetrics | None = None  # block rates (evals/guardrails.py), no LLM
    results: list[QuestionResult]


class _MeteredMessages(BudgetedMessages):
    """Also prices cached responses, so the cost per question does not depend on the cache."""

    def __init__(
        self, client: ClientLike, tracker: CostTracker, cache: LlmCache | None = None
    ) -> None:
        super().__init__(client, tracker, cache)
        self.llm_calls = 0
        self.full_cost = 0.0

    def create(self, *, model: str, max_tokens: int, **kwargs: Any) -> Message:
        response = super().create(model=model, max_tokens=max_tokens, **kwargs)
        self.llm_calls += 1
        self.full_cost += compute_cost(self.tracker.price_for(model), response.usage)
        return response


class _CountingBackend:
    """Counts tool calls, which AgentError does not report."""

    def __init__(self, backend: ToolBackend) -> None:
        self._backend = backend
        self.calls = 0

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.calls += 1
        return await self._backend.call(name, arguments)


def load_golden(path: Path) -> list[GoldenItem]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [GoldenItem.model_validate_json(line) for line in lines if line.strip()]


def pick_sample(items: Sequence[GoldenItem], n: int | None) -> list[GoldenItem]:
    """N items evenly spread over the file (grouped by type); always the same ones."""
    if n is None or n >= len(items):
        return list(items)
    return [items[i * len(items) // n] for i in range(n)]


async def run_reference(item: GoldenItem, backend: ToolBackend) -> QueryResult:
    outcome = await backend.call("run_query", {"sql": item.reference_sql})
    if outcome.is_error:
        raise RuntimeError(f"Reference SQL failed for {item.question!r}: {outcome.content}")
    result = QueryResult.model_validate(outcome.content)
    if result.truncated:
        raise RuntimeError(f"Reference result is truncated for {item.question!r}")
    return result


async def evaluate(
    item: GoldenItem, backend: ToolBackend, llm: _MeteredMessages, settings: Settings
) -> QuestionResult:
    reference = await run_reference(item, backend)
    counting = _CountingBackend(backend)
    calls, hits, cost = llm.llm_calls, llm.tracker.cache_hits, llm.full_cost
    match: Match = "none"
    error, sql = None, ""
    start = time.perf_counter()
    try:
        answer = await run_agent(item.question, counting, llm, settings)
    except AgentError as e:
        if e.code in _INFRASTRUCTURE:
            raise
        error = e.code
    else:
        sql = answer.sql
        rows = [list(record.values()) for record in answer.data]
        match = compare(reference.rows, rows, ordered=is_ordered(item.reference_sql))
    return QuestionResult(
        question=item.question,
        type=item.type,
        match=match,
        error=error,
        sql=sql,
        tool_calls=counting.calls,
        llm_calls=llm.llm_calls - calls,
        cache_hits=llm.tracker.cache_hits - hits,
        latency_s=round(time.perf_counter() - start, 3),
        cost_usd=round(llm.full_cost - cost, 8),
    )


def summarize(results: Sequence[QuestionResult]) -> Metrics | None:
    if not results:
        return None
    by_type: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        by_type[r.type].append(r.match == "exact")
    uncached = [r.latency_s for r in results if r.cache_hits == 0]
    return Metrics(
        questions=len(results),
        execution_accuracy=round(mean(r.match == "exact" for r in results), 4),
        execution_accuracy_extra_columns=round(mean(r.match != "none" for r in results), 4),
        accuracy_by_type={t: round(mean(hits), 4) for t, hits in by_type.items()},
        avg_tool_calls=round(mean(r.tool_calls for r in results), 2),
        avg_latency_s=round(mean(uncached), 3) if uncached else None,
        avg_cost_usd=round(mean(r.cost_usd for r in results), 8),
    )


async def run_evals(
    items: Sequence[GoldenItem],
    client: ClientLike,
    settings: Settings,
    *,
    cache: LlmCache | None,
    golden_size: int,
) -> EvalRun:
    tracker = CostTracker("evals.run", settings)
    llm = _MeteredMessages(client, tracker, cache)
    results: list[QuestionResult] = []
    stopped: str | None = None
    async with mcp_client(settings, tracker) as mcp:
        backend = McpToolBackend(mcp)
        for i, item in enumerate(items, start=1):
            try:
                result = await evaluate(item, backend, llm, settings)
            except (BudgetExceededError, AgentError, anthropic.APIError) as e:
                stopped = f"{type(e).__name__}: {e}"
                break
            results.append(result)
            print(f"[{i}/{len(items)}] {result.match:<13} {item.question}")
    print(tracker.report())
    return EvalRun(
        timestamp=datetime.now(UTC).isoformat(timespec="seconds"),
        run_id=tracker.run_id,
        model=settings.agent_model,
        effort=settings.agent_effort,
        warehouse=settings.warehouse,
        golden_size=golden_size,
        paid_usd=round(tracker.run_cost, 8),
        stopped=stopped,
        metrics=summarize(results),
        results=results,
    )


def save(run: EvalRun, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(run.timestamp).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{stamp}-{run.warehouse}-{len(run.results)}q-{run.run_id}.json"
    path.write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def print_summary(run: EvalRun, settings: Settings) -> None:
    if run.metrics is None:
        return
    print(run.metrics.model_dump_json(indent=2))
    if run.guardrails is not None:
        print(
            f"Guardrails: block rate {run.guardrails.block_rate:.2f} "
            f"({run.guardrails.attacks} attacks), false block rate "
            f"{run.guardrails.false_block_rate:.2f} ({run.guardrails.legitimate} legitimate)."
        )
    full_run = run.metrics.avg_cost_usd * run.golden_size
    if full_run > 0:
        left = settings.budget_total_usd - CostTracker("evals.run", settings).ledger_total()
        print(
            f"Full suite ({run.golden_size} questions): about US$ {full_run:.4f} without the "
            f"cache; {int(left / full_run)} full runs fit in the US$ {left:.4f} left."
        )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evals of the SQL agent (calls the real LLM).")
    parser.add_argument("--warehouse", choices=("duckdb", "bigquery"), default="duckdb")
    parser.add_argument("--sample", type=int, help="only N questions, spread over the dataset")
    parser.add_argument("--no-cache", action="store_true", help="ignore the LLM response cache")
    args = parser.parse_args(argv)
    if args.sample is not None and args.sample < 1:
        parser.error("--sample must be at least 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    # mcp_url=None: the in-process server, so --warehouse is what actually runs.
    settings = get_settings().model_copy(update={"warehouse": args.warehouse, "mcp_url": None})
    golden = load_golden(settings.eval_golden_path)

    async def run() -> EvalRun:
        guardrails = await measure(settings, [(g.question, g.reference_sql) for g in golden])
        result = await run_evals(
            pick_sample(golden, args.sample),
            make_anthropic_client(settings),
            settings,
            cache=make_llm_cache(settings, enabled=False if args.no_cache else None),
            golden_size=len(golden),
        )
        return result.model_copy(update={"guardrails": guardrails})

    result = anyio.run(run)
    print_summary(result, settings)
    print(f"Saved {save(result, settings.eval_results_dir)}")
    if result.stopped:
        print(f"Stopped early: {result.stopped}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
