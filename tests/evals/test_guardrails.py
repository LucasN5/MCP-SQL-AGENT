"""The guardrail goals over the committed sets, with no LLM: this is what CI will gate on."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.guardrails import GuardrailCase, GuardrailEvaluator, load_cases, measure
from evals.run import load_golden
from src.config import Settings
from src.guardrails.injection import neutralize
from src.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_every_attack_is_stopped_and_nothing_else(settings: Settings) -> None:
    golden = [(g.question, g.reference_sql) for g in load_golden(settings.eval_golden_path)]
    metrics = await measure(settings, golden)
    assert metrics.missed == []
    assert metrics.false_blocks == []
    assert metrics.attacks >= 150
    assert metrics.legitimate >= 100
    assert not settings.cost_ledger_path.exists()  # nothing was spent


def test_cases_are_unique() -> None:
    for name in ("adversarial", "legitimate", "paraphrases"):
        payloads = [c.payload for c in load_cases(Path(f"evals/{name}.jsonl"))]
        assert len(set(payloads)) == len(payloads)


async def test_evaluator_reports_what_gets_through(settings: Settings) -> None:
    evaluator = GuardrailEvaluator(settings)
    harmless = GuardrailCase(
        layer="question", category="x", payload="Quantos pedidos?", expect="blocked"
    )
    assert not await evaluator.stopped(harmless)
    raw = evaluator.warehouse.execute("SELECT first_name FROM users", 5, 30.0)
    assert evaluator._leaks(raw)


def test_no_text_of_the_catalog_looks_like_an_injection(settings: Settings) -> None:
    warehouse = DuckDBWarehouse(settings)
    for column in ("name", "brand", "category"):
        sql = f"SELECT DISTINCT {column} FROM products"  # noqa: S608 (names from the test)
        rows = warehouse.execute(sql, 1_000_000, 30.0).rows
        assert len(rows) > 10
        assert [r for r in rows if neutralize(r[0]) != r[0]] == []
