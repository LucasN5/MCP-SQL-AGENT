"""Eval runner with a scripted LLM over DuckDB (free), and checks of the golden dataset."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from anthropic.types import Message

from evals.compare import is_ordered
from evals.run import (
    EvalRun,
    GoldenItem,
    load_golden,
    main,
    pick_sample,
    run_evals,
    run_reference,
    save,
)
from src.agent.backend import connect
from src.config import Settings
from src.costs import CostTracker
from src.llm_cache import LlmCache
from tests.src.agent.fakes import FakeAnthropic, final, message, tool_use

pytestmark = pytest.mark.anyio

GOLDEN = load_golden(Path("evals/golden.jsonl"))
BRANDS = GoldenItem(
    question="Quantas marcas?",
    reference_sql="SELECT COUNT(DISTINCT brand) AS brands FROM products",
    type="count",
)
STATUS = GoldenItem(
    question="Pedidos por status?",
    reference_sql="SELECT status, COUNT(*) AS orders FROM orders GROUP BY status",
    type="ranking",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def eval_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"budget_total_usd": 1.0, "budget_per_run_usd": 0.5})


def answer_with(sql: str) -> list[Message]:
    return [message(tool_use("run_query", sql=sql, tables_used=[], reasoning="r")), final("ok")]


async def _run(
    items: list[GoldenItem], fake: FakeAnthropic, settings: Settings, cache: LlmCache | None = None
) -> EvalRun:
    return await run_evals(items, fake, settings, cache=cache, golden_size=len(items))


# Golden dataset ------------------------------------------------------------------------------


def test_golden_shape() -> None:
    assert len(GOLDEN) == 30
    assert len({item.question for item in GOLDEN}) == len(GOLDEN)
    assert min(Counter(item.type for item in GOLDEN).values()) >= 4
    # Order is only graded where the question asks for it.
    assert {item.type for item in GOLDEN if is_ordered(item.reference_sql)} == {"ranking"}


async def test_golden_references_run_and_rankings_have_no_ties(settings: Settings) -> None:
    async with connect(settings) as backend:
        for item in GOLDEN:
            result = await run_reference(item, backend)
            assert result.rows, item.question
            assert all(v is not None for row in result.rows for v in row), item.question
            if is_ordered(item.reference_sql):
                # One more row than asked: a tie at the cut would make the answer ambiguous.
                head, _, limit = item.reference_sql.rpartition("LIMIT ")
                wider = item.model_copy(update={"reference_sql": f"{head}LIMIT {int(limit) + 1}"})
                values = [row[-1] for row in (await run_reference(wider, backend)).rows]
                assert len(set(values)) == len(values), item.question


def test_sample_is_stable_and_spread() -> None:
    sample = pick_sample(GOLDEN, 5)
    assert len(sample) == 5
    assert sample == pick_sample(GOLDEN, 5)
    assert len({item.type for item in sample}) >= 4
    assert pick_sample(GOLDEN, None) == pick_sample(GOLDEN, 999) == GOLDEN


# Runner --------------------------------------------------------------------------------------


async def test_metrics(eval_settings: Settings) -> None:
    fake = FakeAnthropic(
        *answer_with(BRANDS.reference_sql),
        *answer_with("SELECT status, COUNT(*) AS n, 1 AS one FROM orders GROUP BY status"),
    )
    run = await _run([BRANDS, STATUS], fake, eval_settings)
    assert run.stopped is None
    assert [r.match for r in run.results] == ["exact", "extra_columns"]
    metrics = run.metrics
    assert metrics is not None
    assert metrics.execution_accuracy == 0.5
    assert metrics.execution_accuracy_extra_columns == 1.0
    assert metrics.accuracy_by_type == {"count": 1.0, "ranking": 0.0}
    assert metrics.avg_tool_calls == 1
    assert metrics.avg_latency_s is not None
    assert metrics.avg_cost_usd == pytest.approx(run.paid_usd / 2)


async def test_agent_error_counts_as_wrong(eval_settings: Settings) -> None:
    fake = FakeAnthropic(
        message(tool_use("list_tables")), message({"type": "text", "text": "not json"})
    )
    run = await _run([BRANDS], fake, eval_settings)
    [result] = run.results
    assert (result.match, result.error, result.tool_calls) == ("none", "no_answer", 1)


async def test_cached_rerun_is_free_and_keeps_the_cost_metric(eval_settings: Settings) -> None:
    cache = LlmCache(eval_settings.llm_cache_dir)
    first = await _run(
        [BRANDS],
        FakeAnthropic(*answer_with(BRANDS.reference_sql)),
        eval_settings,
        cache,
    )
    second = await _run([BRANDS], FakeAnthropic(), eval_settings, cache)
    assert first.paid_usd > 0
    assert second.paid_usd == 0
    assert first.metrics is not None and second.metrics is not None
    assert second.metrics.avg_cost_usd == first.metrics.avg_cost_usd
    assert second.metrics.avg_latency_s is None  # a replay says nothing about latency
    assert CostTracker("t", eval_settings).ledger_total() == pytest.approx(first.paid_usd)


async def test_budget_stops_the_run_and_keeps_results(eval_settings: Settings) -> None:
    fake = FakeAnthropic(*answer_with(BRANDS.reference_sql))
    probe = await _run([BRANDS], fake, eval_settings)
    # Room for the first question and nothing else.
    tight = eval_settings.model_copy(
        update={
            "budget_per_run_usd": probe.paid_usd + 0.0011,
            "cost_ledger_path": eval_settings.cost_ledger_path.with_name("tight.jsonl"),
        }
    )
    fake = FakeAnthropic(*answer_with(BRANDS.reference_sql))
    run = await _run([BRANDS, STATUS], fake, tight)
    assert len(run.results) == 1
    assert run.stopped is not None and "BudgetExceededError" in run.stopped


async def test_broken_reference_is_an_error(settings: Settings) -> None:
    broken = BRANDS.model_copy(update={"reference_sql": "SELECT nope FROM products"})
    async with connect(settings) as backend:
        with pytest.raises(RuntimeError, match="Reference SQL failed"):
            await run_reference(broken, backend)


async def test_save(eval_settings: Settings, tmp_path: Path) -> None:
    fake = FakeAnthropic(*answer_with(BRANDS.reference_sql))
    run = await _run([BRANDS], fake, eval_settings)
    path = save(run, tmp_path / "results")
    assert json.loads(path.read_text(encoding="utf-8"))["results"][0]["match"] == "exact"


def test_sample_must_be_positive() -> None:
    with pytest.raises(SystemExit):
        main(["--sample", "0"])
