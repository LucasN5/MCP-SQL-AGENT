import pytest

from src.config import Settings
from src.warehouse.catalog import TABLE_DESCRIPTIONS, normalize_type


@pytest.mark.parametrize(
    ("type_name", "dialect", "expected"),
    [
        ("INTEGER", "bigquery", "INT64"),
        ("FLOAT", "bigquery", "FLOAT64"),
        ("STRING", "bigquery", "STRING"),
        ("TIMESTAMP", "bigquery", "TIMESTAMP"),
        ("BOOLEAN", "bigquery", "BOOL"),
        ("NUMERIC", "bigquery", "NUMERIC"),
        ("BIGINT", "duckdb", "INT64"),
        ("VARCHAR", "duckdb", "STRING"),
        ("DOUBLE", "duckdb", "FLOAT64"),
        ("TIMESTAMP WITH TIME ZONE", "duckdb", "TIMESTAMP"),
        ("DECIMAL(18,3)", "duckdb", "NUMERIC"),
    ],
)
def test_types_are_reported_in_bigquery_names(type_name: str, dialect: str, expected: str) -> None:
    assert normalize_type(type_name, dialect) == expected


def test_every_allowed_table_has_a_description(settings: Settings) -> None:
    assert set(settings.table_allowlist) <= set(TABLE_DESCRIPTIONS)
