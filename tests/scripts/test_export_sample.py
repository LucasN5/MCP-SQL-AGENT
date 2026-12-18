import pytest
import sqlglot

from scripts.export_sample import check_total, sample_queries
from src.config import Settings
from src.costs import BudgetExceededError, CostTracker


def test_one_valid_bigquery_query_per_table(settings: Settings) -> None:
    queries = sample_queries(settings.table_allowlist, 50)
    assert list(queries) == list(settings.table_allowlist)
    for sql in queries.values():
        assert len(sqlglot.parse(sql, read="bigquery")) == 1
    assert "MOD(id, 50) = 0" in queries["users"]
    assert "MOD(user_id, 50) = 0" in queries["orders"]


@pytest.mark.parametrize("modulus", [0, -1, True, "50"])
def test_modulus_must_be_a_positive_int(settings: Settings, modulus: object) -> None:
    with pytest.raises(ValueError, match="positive int"):
        sample_queries(settings.table_allowlist, modulus)  # type: ignore[arg-type]


def test_table_without_query_is_refused() -> None:
    with pytest.raises(ValueError, match="secret_table"):
        sample_queries(("orders", "secret_table"), 50)


def test_export_total_is_checked_against_the_month(settings: Settings) -> None:
    limited = settings.model_copy(update={"max_bytes_per_month": 1_000})
    tracker = CostTracker("test", limited)
    tracker.record_bigquery(600)
    check_total(tracker, 400)
    with pytest.raises(BudgetExceededError):
        check_total(tracker, 401)
