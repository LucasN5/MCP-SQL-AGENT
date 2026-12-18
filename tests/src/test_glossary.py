from pathlib import Path

import pytest

from src.config import Settings
from src.glossary import Glossary, GlossaryEntry, normalize_term
from src.guardrails.sql import validate_sql
from src.warehouse.duckdb import DuckDBWarehouse

PROJECT_GLOSSARY = Glossary.load(Settings().glossary_path)


def _entry(term: str, *aliases: str) -> GlossaryEntry:
    return GlossaryEntry(
        term=term, aliases=list(aliases), definition="d", sql="SELECT 1", tables=[]
    )


def test_normalize_term() -> None:
    assert normalize_term("  Ticket   MÉDIO ") == "ticket medio"


def test_lookup_by_term_or_alias_ignoring_case_and_accents() -> None:
    glossary = Glossary([_entry("taxa de devolução", "return rate")])
    entry = glossary.lookup("Taxa de Devolucao")
    assert entry is not None and entry.term == "taxa de devolução"
    assert glossary.lookup("RETURN RATE") is entry
    assert glossary.lookup("lucro") is None


def test_duplicate_keys_are_refused() -> None:
    with pytest.raises(ValueError, match="defined twice"):
        Glossary([_entry("receita"), _entry("faturamento", "Receita")])


def test_load_validates_the_file(tmp_path: Path) -> None:
    path = tmp_path / "g.yaml"
    path.write_text("- term: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="definition"):
        Glossary.load(path)


def test_project_glossary_has_the_core_terms() -> None:
    for term in ("receita", "ticket médio", "taxa de devolução", "margem bruta"):
        assert PROJECT_GLOSSARY.lookup(term) is not None, term


@pytest.mark.parametrize("entry", PROJECT_GLOSSARY.entries, ids=lambda e: e.term)
def test_glossary_sql_passes_the_guardrail_and_runs(
    entry: GlossaryEntry, settings: Settings
) -> None:
    validated = validate_sql(
        entry.sql,
        allowlist=settings.table_allowlist,
        dataset=settings.bigquery_dataset,
        max_rows=settings.max_rows,
        max_chars=settings.max_sql_chars,
    )
    assert validated.tables == sorted(entry.tables)
    result = DuckDBWarehouse(settings).execute(validated.sql, settings.max_rows, 10)
    assert result.row_count >= 1
    assert any(v is not None for v in result.rows[0])
