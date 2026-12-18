from pathlib import Path

import duckdb
import pytest

from src.config import Settings
from src.warehouse.base import (
    QueryExecutionError,
    QueryTimeoutError,
    UnknownTableError,
    WarehouseUnavailableError,
)
from src.warehouse.duckdb import DuckDBWarehouse, to_duckdb_sql

DATASET = "bigquery-public-data.thelook_ecommerce"
TABLES = ("orders", "users")


@pytest.fixture
def sample_dir(tmp_path: Path) -> Path:
    """Two tiny tables written as Parquet, like data/sample/."""
    con = duckdb.connect()
    con.execute(
        """
        COPY (
            SELECT * FROM (VALUES
                (1, 10, 'Complete', TIMESTAMPTZ '2024-03-05 10:00:00+00', 2),
                (2, 10, 'Returned', TIMESTAMPTZ '2024-03-20 12:00:00+00', 1),
                (3, 20, 'Complete', TIMESTAMPTZ '2024-04-02 08:30:00+00', 3)
            ) t(order_id, user_id, status, created_at, num_of_item)
        ) TO '{dir}/orders.parquet' (FORMAT parquet)
        """.replace("{dir}", str(tmp_path))
    )
    con.execute(
        """
        COPY (
            SELECT * FROM (VALUES
                (10, 'ana@example.com', 'POINT(-46.6 -23.5)'),
                (20, 'bia@example.com', 'POINT(-43.2 -22.9)')
            ) t(id, email, user_geom)
        ) TO '{dir}/users.parquet' (FORMAT parquet)
        """.replace("{dir}", str(tmp_path))
    )
    return tmp_path


@pytest.fixture
def warehouse(settings: Settings, sample_dir: Path) -> DuckDBWarehouse:
    return DuckDBWarehouse(settings.model_copy(update={"table_allowlist": TABLES}), sample_dir)


def test_list_tables_counts_rows_and_describes(warehouse: DuckDBWarehouse) -> None:
    tables = {t.name: t for t in warehouse.list_tables()}
    assert tables["orders"].row_count == 3
    assert tables["users"].row_count == 2
    assert "order" in tables["orders"].description


def test_describe_table_reports_bigquery_types(warehouse: DuckDBWarehouse) -> None:
    schema = warehouse.describe_table("users")
    assert [(c.name, c.type) for c in schema.columns] == [
        ("id", "INT64"),
        ("email", "STRING"),
        ("user_geom", "GEOGRAPHY"),
    ]
    assert len(schema.sample_rows) == 2
    assert schema.sample_rows[0]["email"] == "ana@example.com"


def test_describe_unknown_table(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(UnknownTableError):
        warehouse.describe_table("secrets")


def test_execute_runs_bigquery_sql(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.execute(
        "SELECT DATE_TRUNC(DATE(created_at), MONTH) AS month, COUNT(*) AS n, "
        "SAFE_DIVIDE(SUM(num_of_item), COUNTIF(status = 'Returned')) AS ratio "
        "FROM `bigquery-public-data.thelook_ecommerce.orders` GROUP BY month ORDER BY month",
        max_rows=10,
        timeout_s=5,
    )
    assert result.columns == ["month", "n", "ratio"]
    assert result.rows == [["2024-03-01", 2, 3.0], ["2024-04-01", 1, None]]
    assert result.bytes_processed == 0
    assert not result.truncated


def test_execute_truncates_at_max_rows(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.execute("SELECT order_id FROM orders ORDER BY order_id", 2, 5)
    assert result.rows == [[1], [2]]
    assert result.row_count == 2
    assert result.truncated


def test_timestamps_are_utc_iso(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.execute("SELECT created_at FROM orders WHERE order_id = 1", 1, 5)
    assert result.rows == [["2024-03-05T10:00:00+00:00"]]


def test_execution_error_is_structured(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(QueryExecutionError, match="no_such_column"):
        warehouse.execute("SELECT no_such_column FROM orders", 10, 5)


def test_dry_run_validates_without_running(warehouse: DuckDBWarehouse) -> None:
    assert warehouse.dry_run("SELECT COUNT(*) FROM orders") == 0
    with pytest.raises(QueryExecutionError):
        warehouse.dry_run("SELECT * FROM missing_table")


def test_timeout_interrupts_query(warehouse: DuckDBWarehouse) -> None:
    slow = (
        "SELECT COUNT(*) FROM UNNEST(GENERATE_ARRAY(1, 100000)) a "
        "CROSS JOIN UNNEST(GENERATE_ARRAY(1, 100000)) b"
    )
    with pytest.raises(QueryTimeoutError):
        warehouse.execute(slow, 10, timeout_s=0.2)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('data/sample/users.parquet')",
        "SET enable_external_access = true",
    ],
)
def test_no_access_beyond_loaded_tables(warehouse: DuckDBWarehouse, sql: str) -> None:
    with pytest.raises(QueryExecutionError):
        warehouse.execute(sql, 10, 5)


def test_missing_sample_file(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(WarehouseUnavailableError, match="export_sample"):
        DuckDBWarehouse(settings.model_copy(update={"table_allowlist": ("orders",)}), tmp_path)


def test_committed_sample_has_every_table(settings: Settings) -> None:
    """data/sample/ ships with the repository: tests and CI need no network."""
    warehouse = DuckDBWarehouse(settings)
    assert {t.name for t in warehouse.list_tables() if t.row_count > 0} == set(
        settings.table_allowlist
    )


# Transpilation -------------------------------------------------------------------------


def test_dataset_qualifier_is_removed() -> None:
    sql = (
        "SELECT * FROM `bigquery-public-data.thelook_ecommerce.orders` o "
        "JOIN thelook_ecommerce.users u ON o.user_id = u.id"
    )
    assert to_duckdb_sql(sql, DATASET) == (
        'SELECT * FROM "orders" AS o JOIN users AS u ON o.user_id = u.id'
    )


def test_other_qualifiers_are_kept() -> None:
    assert "other_dataset" in to_duckdb_sql("SELECT * FROM other_dataset.orders", DATASET)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT DATE_TRUNC(d, MONTH) FROM t",
            "SELECT CAST(DATE_TRUNC('MONTH', d) AS DATE) FROM t",
        ),
        (
            "SELECT DATE_ADD(d, INTERVAL 1 DAY) FROM t",
            "SELECT CAST(d + INTERVAL '1' DAY AS DATE) FROM t",
        ),
        (
            "SELECT DATE_SUB(d, INTERVAL 1 DAY) FROM t",
            "SELECT CAST(d - INTERVAL '1' DAY AS DATE) FROM t",
        ),
    ],
)
def test_date_functions_stay_dates(sql: str, expected: str) -> None:
    assert to_duckdb_sql(sql, DATASET) == expected


def test_date_functions_return_dates_when_run(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.execute(
        "SELECT DATE_ADD(DATE '2024-01-31', INTERVAL 1 DAY) AS a, "
        "DATE_SUB(DATE '2024-03-01', INTERVAL 1 DAY) AS b, "
        "DATE_TRUNC(DATE '2024-03-15', MONTH) AS c",
        1,
        5,
    )
    assert result.rows == [["2024-02-01", "2024-02-29", "2024-03-01"]]


@pytest.mark.parametrize("sql", ["SELECT 1; SELECT 2", "SELECT FROM WHERE ("])
def test_invalid_sql_is_an_execution_error(sql: str) -> None:
    with pytest.raises(QueryExecutionError):
        to_duckdb_sql(sql, DATASET)
