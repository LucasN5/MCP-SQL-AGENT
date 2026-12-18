"""Same BigQuery SQL on both adapters must give the same answer (needs BigQuery credentials).

    uv run pytest -m integration

The sample is a slice of the dataset, and thelook_ecommerce is regenerated daily, so table
contents cannot be compared value by value. What must hold:
- the catalog (columns and types) is identical, so the agent sees the same tables;
- SQL over literals, which is deterministic, returns identical values: this checks the
  sqlglot transpilation function by function (and bills 0 bytes);
- queries over a table return the same columns and value types;
- distribution_centers, small and static, returns identical rows.

The BigQuery queries go through the adapter, so they are dry-run, limited and recorded in the
project's ledger like any other.
"""

from __future__ import annotations

import pytest

from src.config import Settings
from src.costs import CostTracker
from src.warehouse.base import QueryResult
from src.warehouse.bigquery import BigQueryWarehouse
from src.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.integration

LITERAL_QUERIES = [
    "SELECT DATE_TRUNC(DATE '2024-03-15', MONTH) AS v",
    "SELECT TIMESTAMP_TRUNC(TIMESTAMP '2024-03-15 10:20:00+00', DAY) AS v",
    "SELECT EXTRACT(YEAR FROM TIMESTAMP '2024-03-15 10:20:00+00') AS v",
    "SELECT DATE(TIMESTAMP '2024-03-15 23:59:00+00') AS v",
    "SELECT FORMAT_DATE('%Y-%m', DATE '2024-03-15') AS v",
    "SELECT DATE_ADD(DATE '2024-01-31', INTERVAL 1 DAY) AS v",
    "SELECT DATE_SUB(DATE '2024-03-01', INTERVAL 1 DAY) AS v",
    "SELECT DATE_DIFF(DATE '2024-03-15', DATE '2024-03-01', DAY) AS v",
    "SELECT TIMESTAMP_DIFF(TIMESTAMP '2024-03-02', TIMESTAMP '2024-03-01', HOUR) AS v",
    "SELECT SAFE_DIVIDE(10, 4) AS a, SAFE_DIVIDE(1, 0) AS b",
    "SELECT 7 / 2 AS a, DIV(7, 2) AS b, MOD(7, 2) AS c",
    "SELECT ROUND(2.345, 2) AS v",
    "SELECT CAST(42 AS STRING) AS a, CAST('42' AS INT64) AS b",
    "SELECT CONCAT('a', 'b', 'c') AS a, LOWER('AbC') AS b, UPPER('aBc') AS c, LENGTH('abc') AS d",
    "SELECT IF(1 > 0, 'yes', 'no') AS a, COALESCE(NULL, 3) AS b, IFNULL(NULL, 'x') AS c",
    "SELECT CASE WHEN 2 > 1 THEN 'big' ELSE 'small' END AS v",
    "SELECT COUNTIF(x > 1) AS a, SUM(x) AS b, AVG(x) AS c FROM UNNEST([1, 2, 3]) AS x",
    "SELECT STRING_AGG(x, ',' ORDER BY x) AS v FROM UNNEST(['b', 'a', 'c']) AS x",
    "SELECT APPROX_COUNT_DISTINCT(x) AS v FROM UNNEST([1, 1, 2]) AS x",
    "SELECT x, RANK() OVER (ORDER BY x DESC) AS r FROM UNNEST([10, 30, 20]) AS x ORDER BY x",
]

TABLE_QUERIES = [
    "SELECT * FROM distribution_centers ORDER BY id LIMIT 3",
    "SELECT name, DATE_TRUNC(DATE(CURRENT_TIMESTAMP()), MONTH) AS m, latitude * 2 AS lat2 "
    "FROM `bigquery-public-data.thelook_ecommerce.distribution_centers` ORDER BY id LIMIT 3",
]


@pytest.fixture(scope="module")
def warehouses() -> tuple[BigQueryWarehouse, DuckDBWarehouse]:
    settings = Settings()
    if not settings.gcp_project_id or settings.gcp_sa_key_json is None:
        pytest.skip("GCP_PROJECT_ID / GCP_SA_KEY_JSON not set")
    tracker = CostTracker("test_parity", settings)
    return BigQueryWarehouse(settings, tracker), DuckDBWarehouse(settings)


def _both(
    warehouses: tuple[BigQueryWarehouse, DuckDBWarehouse], sql: str
) -> tuple[QueryResult, QueryResult]:
    bigquery, duckdb = warehouses
    return bigquery.execute(sql, 10, 30), duckdb.execute(sql, 10, 30)


def _types(result: QueryResult) -> list[list[str]]:
    return [[type(v).__name__ for v in row] for row in result.rows]


def test_catalogs_match(warehouses: tuple[BigQueryWarehouse, DuckDBWarehouse]) -> None:
    bigquery, duckdb = warehouses
    for table in bigquery.allowlist:
        remote, local = bigquery.describe_table(table), duckdb.describe_table(table)
        assert remote.columns == local.columns, table
        assert remote.description == local.description


@pytest.mark.parametrize("sql", LITERAL_QUERIES)
def test_literal_sql_gives_identical_values(
    warehouses: tuple[BigQueryWarehouse, DuckDBWarehouse], sql: str
) -> None:
    remote, local = _both(warehouses, sql)
    assert remote.bytes_processed == 0
    assert (local.columns, local.rows) == (remote.columns, remote.rows)


@pytest.mark.parametrize("sql", TABLE_QUERIES)
def test_table_sql_gives_same_shape(
    warehouses: tuple[BigQueryWarehouse, DuckDBWarehouse], sql: str
) -> None:
    remote, local = _both(warehouses, sql)
    assert local.columns == remote.columns
    assert _types(local) == _types(remote)


def test_static_table_is_identical(
    warehouses: tuple[BigQueryWarehouse, DuckDBWarehouse],
) -> None:
    remote, local = _both(warehouses, "SELECT * FROM distribution_centers ORDER BY id")
    assert local.rows == remote.rows
