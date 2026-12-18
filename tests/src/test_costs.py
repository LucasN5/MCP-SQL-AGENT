import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.config import GB, Settings
from src.costs import (
    BudgetedMessages,
    BudgetExceededError,
    CostTracker,
    MissingApiKeyError,
    QueryTooExpensiveError,
    compute_cost,
    make_anthropic_client,
)
from src.llm_cache import LlmCache

MODEL = "claude-haiku-5-5"


@dataclass
class FakeUsage:
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None


def make_message(input_tokens: int, output_tokens: int, text: str = "ok") -> Message:
    return Message.model_validate(
        {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }
    )


@dataclass
class FakeMessages:
    input_tokens: int = 10
    output_tokens: int = 10
    calls: list[dict[str, Any]] = field(default_factory=list)

    def create(self, **kwargs: Any) -> Message:
        self.calls.append(kwargs)
        return make_message(self.input_tokens, self.output_tokens, f"answer {len(self.calls)}")


@dataclass
class FakeClient:
    messages: FakeMessages


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        cost_ledger_path=tmp_path / "ledger.jsonl",
        llm_cache_dir=tmp_path / "llm_cache",
        **overrides,
    )


def ask(budgeted: BudgetedMessages, max_tokens: int = 1000, text: str = "Olá") -> Message:
    return budgeted.create(
        model=MODEL, max_tokens=max_tokens, messages=[{"role": "user", "content": text}]
    )


def ledger_lines(settings: Settings) -> list[dict[str, Any]]:
    path = settings.cost_ledger_path
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# Pricing ------------------------------------------------------------------------------


def test_compute_cost_uses_input_and_output_rates(tmp_path: Path) -> None:
    price = make_settings(tmp_path).model_prices[MODEL]
    cost = compute_cost(price, FakeUsage(input_tokens=100_000, output_tokens=100_000))
    assert cost == pytest.approx((0.10 + 0.50) / 10)


def test_compute_cost_applies_cache_multipliers(tmp_path: Path) -> None:
    price = make_settings(tmp_path).model_prices[MODEL]
    usage = FakeUsage(0, 0, cache_creation_input_tokens=50_000, cache_read_input_tokens=50_000)
    assert compute_cost(price, usage) == pytest.approx((0.10 * 1.25 + 0.10 * 0.1) / 20)


def test_compute_cost_uses_long_context_rates_above_threshold(tmp_path: Path) -> None:
    price = make_settings(tmp_path).model_prices[MODEL]
    cost = compute_cost(price, FakeUsage(input_tokens=200_000, output_tokens=0))
    assert cost == pytest.approx(200_000 * 0.50 / 1_000_000)


# LLM budget and ledger ----------------------------------------------------------------


def test_call_is_recorded_in_ledger_in_project_1_format(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    tracker = CostTracker("test_script", settings)
    ask(BudgetedMessages(FakeClient(FakeMessages(2000, 1000)), tracker))

    (entry,) = ledger_lines(settings)
    assert list(entry) == [
        "timestamp",
        "script",
        "run_id",
        "model",
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "cost_usd",
    ]
    assert entry["script"] == "test_script"
    assert entry["model"] == MODEL
    assert entry["input_tokens"] == 2000
    assert entry["cost_usd"] == pytest.approx((2000 * 0.10 + 1000 * 0.50) / 1e6)
    assert tracker.run_cost == pytest.approx(entry["cost_usd"])
    assert tracker.ledger_total() == pytest.approx(entry["cost_usd"])


def test_per_run_budget_blocks_call_before_it_happens(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_per_run_usd=0.0001, budget_total_usd=10.0)
    messages = FakeMessages()

    with pytest.raises(BudgetExceededError, match="Per-run budget"):
        ask(BudgetedMessages(FakeClient(messages), CostTracker("t", settings)), max_tokens=1000)

    assert messages.calls == []
    assert not settings.cost_ledger_path.exists()


def test_per_run_budget_counts_previous_calls(tmp_path: Path) -> None:
    # Each call: worst case 1000 output tokens = US$ 0.0005; real usage costs US$ 0.0005.
    settings = make_settings(tmp_path, budget_per_run_usd=0.0012, budget_total_usd=10.0)
    messages = FakeMessages(input_tokens=0, output_tokens=1000)
    budgeted = BudgetedMessages(FakeClient(messages), CostTracker("t", settings))

    ask(budgeted, text="1")
    ask(budgeted, text="2")
    with pytest.raises(BudgetExceededError):
        ask(budgeted, text="3")
    assert len(messages.calls) == 2


def test_total_budget_includes_previous_runs_from_ledger(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=1.0, budget_per_run_usd=1.0)
    settings.cost_ledger_path.write_text(json.dumps({"cost_usd": 0.9999}) + "\n")
    messages = FakeMessages()

    with pytest.raises(BudgetExceededError, match="Project budget"):
        ask(BudgetedMessages(FakeClient(messages), CostTracker("t", settings)))
    assert messages.calls == []


def test_unknown_model_is_refused(tmp_path: Path) -> None:
    tracker = CostTracker("t", make_settings(tmp_path))
    with pytest.raises(ValueError, match="No price configured"):
        BudgetedMessages(FakeClient(FakeMessages()), tracker).create(
            model="unknown-model", max_tokens=10, messages=[]
        )


def test_report_shows_run_and_total(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=3.0, budget_per_run_usd=0.25)
    report = CostTracker("t", settings).report()
    assert "this run: US$ 0.0000 (limit US$ 0.25)" in report
    assert "of US$ 3.00" in report
    assert "BigQuery" not in report


def test_settings_read_budget_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUDGET_TOTAL_USD", "35")
    monkeypatch.setenv("BUDGET_PER_RUN_USD", "0.05")
    settings = Settings()
    assert settings.budget_total_usd == 35.0
    assert settings.budget_per_run_usd == 0.05


# API key ------------------------------------------------------------------------------


def test_client_ignores_anthropic_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SQL_AGENT_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-be-used")
    with pytest.raises(MissingApiKeyError):
        make_anthropic_client(Settings())


def test_client_uses_project_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQL_AGENT_ANTHROPIC_API_KEY", "sk-test-fake")
    client = make_anthropic_client(Settings())
    assert client.api_key == "sk-test-fake"


# Response cache -----------------------------------------------------------------------


def test_cached_question_costs_nothing_the_second_time(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    messages = FakeMessages(100, 50)
    cache = LlmCache(settings.llm_cache_dir)

    first = ask(BudgetedMessages(FakeClient(messages), CostTracker("run1", settings), cache))
    tracker = CostTracker("run2", settings)
    second = ask(BudgetedMessages(FakeClient(messages), tracker, cache))

    assert len(messages.calls) == 1
    assert second == first
    assert len(ledger_lines(settings)) == 1
    assert tracker.run_cost == 0.0
    assert (tracker.calls, tracker.cache_hits) == (0, 1)


def test_cache_hit_needs_no_budget(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    cache = LlmCache(settings.llm_cache_dir)
    ask(BudgetedMessages(FakeClient(FakeMessages()), CostTracker("record", settings), cache))

    # CI: budget 0 and no API key, yet recorded answers replay.
    replay_settings = settings.model_copy(update={"budget_per_run_usd": 0.0})
    messages = FakeMessages()
    ask(BudgetedMessages(FakeClient(messages), CostTracker("ci", replay_settings), cache))
    assert messages.calls == []


def test_different_request_is_a_cache_miss(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    messages = FakeMessages()
    budgeted = BudgetedMessages(
        FakeClient(messages), CostTracker("t", settings), LlmCache(settings.llm_cache_dir)
    )
    ask(budgeted, text="receita por estado")
    ask(budgeted, text="receita por país")
    ask(budgeted, text="receita por estado", max_tokens=500)
    assert len(messages.calls) == 3


def test_without_cache_every_call_is_paid(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    messages = FakeMessages()
    budgeted = BudgetedMessages(FakeClient(messages), CostTracker("t", settings), cache=None)
    ask(budgeted)
    ask(budgeted)
    assert len(messages.calls) == 2
    assert len(ledger_lines(settings)) == 2


def test_budget_refusal_writes_nothing_to_cache(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, budget_per_run_usd=0.0, budget_total_usd=10.0)
    cache = LlmCache(settings.llm_cache_dir)
    with pytest.raises(BudgetExceededError):
        ask(BudgetedMessages(FakeClient(FakeMessages()), CostTracker("t", settings), cache))
    assert not settings.llm_cache_dir.exists()


# BigQuery bytes -----------------------------------------------------------------------


def test_bigquery_query_is_recorded_with_bytes_and_zero_cost(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    tracker = CostTracker("export_sample", settings)
    tracker.record_bigquery(123_456)

    (entry,) = ledger_lines(settings)
    assert entry["model"] == "bigquery"
    assert entry["cost_usd"] == 0
    assert entry["bytes_processed"] == 123_456
    assert entry["input_tokens"] == entry["output_tokens"] == 0
    assert tracker.ledger_total() == 0.0
    assert tracker.month_bytes() == 123_456


def test_query_above_per_query_limit_is_too_expensive(tmp_path: Path) -> None:
    tracker = CostTracker("t", make_settings(tmp_path, max_bytes_per_query=1 * GB))
    tracker.check_bytes(1 * GB)
    with pytest.raises(QueryTooExpensiveError, match="per-query limit"):
        tracker.check_bytes(1 * GB + 1)


def test_monthly_byte_limit_counts_only_this_month(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, max_bytes_per_query=10 * GB, max_bytes_per_month=10 * GB)
    this_month = datetime.now(UTC).strftime("%Y-%m")
    entries = [
        {"timestamp": f"{this_month}-01T00:00:00+00:00", "model": "bigquery",
         "cost_usd": 0, "bytes_processed": 6 * GB},
        {"timestamp": "2000-01-01T00:00:00+00:00", "model": "bigquery",
         "cost_usd": 0, "bytes_processed": 50 * GB},
        {"timestamp": f"{this_month}-01T00:00:00+00:00", "model": MODEL, "cost_usd": 0.01},
    ]  # fmt: skip
    settings.cost_ledger_path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    tracker = CostTracker("t", settings)

    assert tracker.month_bytes() == 6 * GB
    tracker.check_bytes(4 * GB)
    with pytest.raises(BudgetExceededError, match="Monthly BigQuery limit"):
        tracker.check_bytes(4 * GB + 1)


def test_report_includes_bigquery_bytes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, max_bytes_per_month=100 * GB)
    tracker = CostTracker("t", settings)
    tracker.record_bigquery(2_500_000)
    assert "BigQuery: 1 queries, 2.50 MB this run, 2.50 MB this month of 100.00 GB" in (
        tracker.report()
    )


# Tracing ------------------------------------------------------------------------------


def test_llm_call_is_traced_with_cost(tmp_path: Path, spans: InMemorySpanExporter) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    budgeted = BudgetedMessages(FakeClient(FakeMessages(1000, 200)), CostTracker("t", settings))
    ask(budgeted)
    (span,) = spans.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert attributes["sql.model"] == MODEL
    assert attributes["sql.input_tokens"] == 1000
    assert attributes["sql.output_tokens"] == 200
    assert attributes["sql.cost_usd"] == pytest.approx(budgeted.tracker.run_cost)
    assert attributes["sql.cache_hit"] is False
    # The Anthropic SDK reports gen_ai.* itself: repeating it would double-count tokens.
    assert not any(key.startswith("gen_ai.") for key in attributes)


def test_cache_hit_is_traced(tmp_path: Path, spans: InMemorySpanExporter) -> None:
    settings = make_settings(tmp_path, budget_total_usd=10.0, budget_per_run_usd=1.0)
    budgeted = BudgetedMessages(
        FakeClient(FakeMessages()), CostTracker("t", settings), LlmCache(settings.llm_cache_dir)
    )
    ask(budgeted)
    ask(budgeted)
    hit = spans.get_finished_spans()[-1]
    assert dict(hit.attributes or {})["sql.cache_hit"] is True


def test_budget_refusal_is_traced_as_error(tmp_path: Path, spans: InMemorySpanExporter) -> None:
    settings = make_settings(tmp_path, budget_per_run_usd=0.0, budget_total_usd=10.0)
    with pytest.raises(BudgetExceededError):
        ask(BudgetedMessages(FakeClient(FakeMessages()), CostTracker("t", settings)))
    (span,) = spans.get_finished_spans()
    assert not span.status.is_ok
