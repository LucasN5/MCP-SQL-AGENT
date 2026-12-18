"""Cost control for every paid call: LLM tokens and BigQuery bytes.

- Cost of each LLM call is computed from the response `usage` and appended to the ledger
  (data/cost_ledger.jsonl), in the same format as projects 1 and 3.
- Before each LLM call, the worst-case cost (estimated input + max_tokens output) is checked
  against the per-run and project-wide budgets; exceeding either raises BudgetExceededError.
  Never work around it: ask for the limit to be raised (env BUDGET_TOTAL_USD / BUDGET_PER_RUN_USD).
- A response found in the LLM cache (src/llm_cache.py) costs nothing and is not recorded.
- BigQuery queries are recorded with model "bigquery", cost_usd 0 and `bytes_processed`.
  Before running one, its dry-run estimate is checked against max_bytes_per_query
  (QueryTooExpensiveError) and the month's total against max_bytes_per_month
  (BudgetExceededError).
- Each call is also a tracing span with its model, tokens and cost (src/tracing.py).
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any, Protocol

from anthropic import Anthropic
from anthropic.types import Message
from opentelemetry import trace
from opentelemetry.trace import Span

from src.config import ModelPrice, Settings, get_settings
from src.llm_cache import LlmCache, cache_key

BIGQUERY_MODEL = "bigquery"

_tracer = trace.get_tracer(__name__)


class BudgetExceededError(RuntimeError):
    pass


class QueryTooExpensiveError(RuntimeError):
    pass


class MissingApiKeyError(RuntimeError):
    pass


class UsageLike(Protocol):
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int | None
    cache_read_input_tokens: int | None


class MessagesApi(Protocol):
    @property
    def create(self) -> Callable[..., Any]: ...


class ClientLike(Protocol):
    @property
    def messages(self) -> MessagesApi: ...


def compute_cost(price: ModelPrice, usage: UsageLike) -> float:
    cache_write = usage.cache_creation_input_tokens or 0
    cache_read = usage.cache_read_input_tokens or 0
    prompt_tokens = usage.input_tokens + cache_write + cache_read
    in_rate, out_rate = _rates(price, prompt_tokens)
    input_equiv = (
        usage.input_tokens
        + cache_write * price.cache_write_multiplier
        + cache_read * price.cache_read_multiplier
    )
    return (input_equiv * in_rate + usage.output_tokens * out_rate) / 1_000_000


def _rates(price: ModelPrice, prompt_tokens: int) -> tuple[float, float]:
    threshold = price.long_context_threshold
    if threshold is not None and prompt_tokens > threshold:
        return (
            price.long_input_per_mtok or price.input_per_mtok,
            price.long_output_per_mtok or price.output_per_mtok,
        )
    return price.input_per_mtok, price.output_per_mtok


def estimate_tokens(text: str, chars_per_token: float) -> int:
    return math.ceil(len(text) / chars_per_token)


def format_bytes(n: int) -> str:
    for unit, size in (("GB", 10**9), ("MB", 10**6), ("KB", 10**3)):
        if n >= size:
            return f"{n / size:.2f} {unit}"
    return f"{n} B"


class CostTracker:
    """Tracks the cost of one script execution (or API request) against the budgets."""

    def __init__(self, script: str, settings: Settings | None = None) -> None:
        self.script = script
        self.settings = settings or get_settings()
        self.run_id = uuid.uuid4().hex[:12]
        self.run_cost = 0.0
        self.calls = 0
        self.cache_hits = 0
        self.run_bytes = 0
        self.queries = 0

    # Ledger ---------------------------------------------------------------------------

    def _entries(self) -> Iterator[dict[str, Any]]:
        path = self.settings.cost_ledger_path
        if not path.exists():
            return
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)

    def _append(self, entry: dict[str, Any]) -> None:
        path = self.settings.cost_ledger_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _base_entry(self, model: str) -> dict[str, Any]:
        return {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "script": self.script,
            "run_id": self.run_id,
            "model": model,
        }

    def ledger_total(self) -> float:
        return float(sum(e["cost_usd"] for e in self._entries()))

    def month_bytes(self, now: datetime | None = None) -> int:
        """BigQuery bytes processed in the current calendar month (UTC), across all runs."""
        month = (now or datetime.now(UTC)).strftime("%Y-%m")
        return sum(
            int(e.get("bytes_processed", 0))
            for e in self._entries()
            if e.get("model") == BIGQUERY_MODEL and str(e.get("timestamp", "")).startswith(month)
        )

    # LLM ------------------------------------------------------------------------------

    def price_for(self, model: str) -> ModelPrice:
        try:
            return self.settings.model_prices[model]
        except KeyError:
            raise ValueError(
                f"No price configured for model {model!r}; add it to model_prices in src/config.py"
            ) from None

    def estimate_call_cost(self, model: str, input_tokens: int, max_output_tokens: int) -> float:
        price = self.price_for(model)
        in_rate, out_rate = _rates(price, input_tokens)
        return (input_tokens * in_rate + max_output_tokens * out_rate) / 1_000_000

    def check(self, estimated_cost: float) -> None:
        s = self.settings
        if self.run_cost + estimated_cost > s.budget_per_run_usd:
            raise BudgetExceededError(
                f"Per-run budget would be exceeded: this run spent US$ {self.run_cost:.4f}, "
                f"next call estimated at US$ {estimated_cost:.4f}, limit US$ "
                f"{s.budget_per_run_usd:.2f}. Ask to raise BUDGET_PER_RUN_USD."
            )
        total = self.ledger_total()
        if total + estimated_cost > s.budget_total_usd:
            raise BudgetExceededError(
                f"Project budget would be exceeded: total spent US$ {total:.4f}, "
                f"next call estimated at US$ {estimated_cost:.4f}, limit US$ "
                f"{s.budget_total_usd:.2f}. Ask to raise BUDGET_TOTAL_USD."
            )

    def record(self, model: str, usage: UsageLike) -> float:
        cost = compute_cost(self.price_for(model), usage)
        self._append(
            self._base_entry(model)
            | {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
                "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
                "cost_usd": round(cost, 8),
            }
        )
        self.run_cost += cost
        self.calls += 1
        return cost

    # BigQuery -------------------------------------------------------------------------

    def check_bytes(self, estimated_bytes: int) -> None:
        """Refuse a query whose dry-run estimate breaks the per-query or monthly byte limit."""
        s = self.settings
        if estimated_bytes > s.max_bytes_per_query:
            raise QueryTooExpensiveError(
                f"Query would process {format_bytes(estimated_bytes)}, above the per-query "
                f"limit of {format_bytes(s.max_bytes_per_query)}. Filter by date or select "
                "fewer columns."
            )
        month = self.month_bytes()
        if month + estimated_bytes > s.max_bytes_per_month:
            raise BudgetExceededError(
                f"Monthly BigQuery limit would be exceeded: {format_bytes(month)} processed this "
                f"month, next query estimated at {format_bytes(estimated_bytes)}, limit "
                f"{format_bytes(s.max_bytes_per_month)}. Ask to raise MAX_BYTES_PER_MONTH."
            )

    def record_bigquery(self, bytes_processed: int) -> None:
        self._append(
            self._base_entry(BIGQUERY_MODEL)
            | {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "cost_usd": 0,
                "bytes_processed": bytes_processed,
            }
        )
        self.run_bytes += bytes_processed
        self.queries += 1

    # Report ---------------------------------------------------------------------------

    def report(self) -> str:
        s = self.settings
        text = (
            f"[{self.script}] {self.calls} calls ({self.cache_hits} from cache) | this run: "
            f"US$ {self.run_cost:.4f} (limit US$ {s.budget_per_run_usd:.2f}) | project total: "
            f"US$ {self.ledger_total():.4f} of US$ {s.budget_total_usd:.2f}"
        )
        if self.queries:
            text += (
                f" | BigQuery: {self.queries} queries, {format_bytes(self.run_bytes)} this run, "
                f"{format_bytes(self.month_bytes())} this month of "
                f"{format_bytes(s.max_bytes_per_month)}"
            )
        return text


class BudgetedMessages:
    """messages.create() with response cache, budget check before and cost record after."""

    def __init__(
        self, client: ClientLike, tracker: CostTracker, cache: LlmCache | None = None
    ) -> None:
        self._client = client
        self.tracker = tracker
        self.cache = cache

    def create(self, *, model: str, max_tokens: int, **kwargs: Any) -> Message:
        # The Anthropic SDK emits its own GenAI span for the HTTP call, nested in this one.
        with _call_span("chat", model, self.tracker) as span:
            key = cache_key({"model": model, "max_tokens": max_tokens, **kwargs})
            if self.cache is not None and (cached := self.cache.get(key)) is not None:
                self.tracker.cache_hits += 1
                span.set_attribute("sql.cache_hit", True)
                return cached
            span.set_attribute("sql.cache_hit", False)
            chars_per_token = self.tracker.settings.chars_per_token_estimate
            input_tokens = estimate_tokens(_prompt_text(kwargs), chars_per_token)
            self.tracker.check(self.tracker.estimate_call_cost(model, input_tokens, max_tokens))
            response: Message = self._client.messages.create(
                model=model, max_tokens=max_tokens, **kwargs
            )
            cost = self.tracker.record(model, response.usage)
            _set_usage(span, response.usage, cost)
            if self.cache is not None:
                self.cache.put(key, response)
            return response


def _call_span(operation: str, model: str, tracker: CostTracker) -> AbstractContextManager[Span]:
    """Span for one paid call: cache lookup, budget check, call and cost."""
    attributes = {
        "sql.operation": operation,
        "sql.model": model,
        "sql.script": tracker.script,
        "sql.run_id": tracker.run_id,
    }
    return _tracer.start_as_current_span(f"budgeted {operation} {model}", attributes=attributes)


def _set_usage(span: Span, usage: UsageLike, cost: float) -> None:
    span.set_attribute("sql.input_tokens", usage.input_tokens)
    span.set_attribute("sql.output_tokens", usage.output_tokens)
    span.set_attribute("sql.cost_usd", round(cost, 8))


def _prompt_text(kwargs: Mapping[str, Any]) -> str:
    parts = [kwargs.get("system"), kwargs.get("messages"), kwargs.get("tools")]
    return json.dumps([p for p in parts if p is not None], ensure_ascii=False, default=str)


def make_anthropic_client(settings: Settings | None = None) -> Anthropic:
    """Anthropic client with the project key passed explicitly (never ANTHROPIC_API_KEY)."""
    s = settings or get_settings()
    if s.sql_agent_anthropic_api_key is None:
        raise MissingApiKeyError("SQL_AGENT_ANTHROPIC_API_KEY is not set (Codespaces secret).")
    return Anthropic(api_key=s.sql_agent_anthropic_api_key.get_secret_value())
