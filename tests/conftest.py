from collections.abc import Iterator
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Isolated ledger and LLM cache; budgets are set explicitly by each test that needs them."""
    return Settings(
        cost_ledger_path=tmp_path / "ledger.jsonl",
        llm_cache_dir=tmp_path / "llm_cache",
    )


@pytest.fixture(scope="session")
def _span_exporter() -> InMemorySpanExporter:
    """One in-memory exporter on the global SDK provider (set once per process)."""
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


@pytest.fixture
def spans(_span_exporter: InMemorySpanExporter) -> Iterator[InMemorySpanExporter]:
    """Finished spans of the current test: `spans.get_finished_spans()`."""
    _span_exporter.clear()
    yield _span_exporter
    _span_exporter.clear()
