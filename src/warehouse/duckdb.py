"""DuckDB adapter over the local sample (data/sample/*.parquet): tests, evals and CI.

The agent writes BigQuery SQL; this adapter transpiles it to DuckDB with sqlglot, so the
same query runs on both warehouses:
- names qualified with the BigQuery dataset (`bigquery-public-data.thelook_ecommerce.orders`)
  become bare table names;
- `DATE_TRUNC`, `DATE_ADD` and `DATE_SUB` keep returning a DATE, as in BigQuery (DuckDB's
  translations return TIMESTAMP).

Defense in depth, on top of the SQL guardrail: the sample is loaded into in-memory tables,
then external access (files, HTTP) is disabled and the configuration is locked, so a query
cannot read anything beyond these tables nor turn the protection off.
"""

from __future__ import annotations

import threading
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from src.config import Settings
from src.warehouse.base import (
    ColumnInfo,
    JsonScalar,
    QueryExecutionError,
    QueryResult,
    QueryTimeoutError,
    TableInfo,
    TableSchema,
    Warehouse,
    WarehouseUnavailableError,
    to_json_value,
)
from src.warehouse.catalog import GEOGRAPHY_COLUMNS, normalize_type, table_description

# BigQuery functions that return a DATE where DuckDB's translation returns a TIMESTAMP.
_DATE_RESULT: tuple[type[exp.Expression], ...] = (exp.DateTrunc, exp.DateAdd, exp.DateSub)


def to_duckdb_sql(sql: str, dataset: str) -> str:
    """BigQuery SQL (one statement) -> DuckDB SQL over the bare sample tables."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="bigquery") if s is not None]
    except SqlglotError as e:
        raise QueryExecutionError(f"Could not parse SQL: {e}") from None
    if len(statements) != 1:
        raise QueryExecutionError(f"Expected one SQL statement, got {len(statements)}.")
    tree = statements[0]
    project, _, dataset_name = dataset.rpartition(".")
    for table in tree.find_all(exp.Table):
        if table.db == dataset_name and table.catalog in ("", project):
            table.set("db", None)
            table.set("catalog", None)
    for node in list(tree.find_all(*_DATE_RESULT)):
        node.replace(exp.cast(node.copy(), exp.DataType.Type.DATE))
    return tree.sql(dialect="duckdb")


def _load_sample(sample_dir: Path, tables: tuple[str, ...]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("SET GLOBAL TimeZone = 'UTC'")
    for name in tables:
        path = sample_dir / f"{name}.parquet"
        if not path.exists():
            raise WarehouseUnavailableError(
                f"Sample table {path} not found; run `uv run python -m scripts.export_sample`."
            )
        con.read_parquet(str(path)).create(name)
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


class DuckDBWarehouse(Warehouse):
    def __init__(self, settings: Settings, sample_dir: Path | None = None) -> None:
        super().__init__(settings.table_allowlist)
        self.settings = settings
        self._con = _load_sample(sample_dir or settings.sample_dir, self.allowlist)

    def _cursor(self) -> duckdb.DuckDBPyConnection:
        """One cursor per call: DuckDB connections must not be shared between threads."""
        return self._con.cursor()

    def list_tables(self) -> list[TableInfo]:
        cur = self._cursor()
        return [
            TableInfo(
                name=name,
                description=table_description(name),
                row_count=len(cur.table(name)),
            )
            for name in self.allowlist
        ]

    def describe_table(self, name: str) -> TableSchema:
        relation = self._cursor().table(self.check_table(name))
        columns = [
            ColumnInfo(
                name=col,
                type=_column_type(col, str(typ)),
            )
            for col, typ in zip(relation.columns, relation.types, strict=True)
        ]
        rows = relation.limit(self.settings.describe_sample_rows).fetchall()
        sample = [_record(relation.columns, row) for row in rows]
        return TableSchema(
            name=name, description=table_description(name), columns=columns, sample_rows=sample
        )

    def dry_run(self, sql: str) -> int:
        """Validate the query (parse, transpile, plan) without running it; reads 0 bytes."""
        duck_sql = to_duckdb_sql(sql, self.settings.bigquery_dataset)
        try:
            self._cursor().execute(f"EXPLAIN {duck_sql}")
        except duckdb.Error as e:
            raise QueryExecutionError(str(e)) from None
        return 0

    def execute(self, sql: str, max_rows: int, timeout_s: float) -> QueryResult:
        duck_sql = to_duckdb_sql(sql, self.settings.bigquery_dataset)
        cur = self._cursor()
        timer = threading.Timer(timeout_s, cur.interrupt)
        timer.start()
        try:
            cur.execute(duck_sql)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
        except duckdb.InterruptException:
            raise QueryTimeoutError("Query exceeded the time limit and was cancelled.") from None
        except duckdb.Error as e:
            raise QueryExecutionError(str(e)) from None
        finally:
            timer.cancel()
        return QueryResult(
            columns=columns,
            rows=[[to_json_value(v) for v in row] for row in rows[:max_rows]],
            row_count=min(len(rows), max_rows),
            bytes_processed=0,
            truncated=len(rows) > max_rows,
        )


def _column_type(column: str, duckdb_type: str) -> str:
    return "GEOGRAPHY" if column in GEOGRAPHY_COLUMNS else normalize_type(duckdb_type, "duckdb")


def _record(names: list[str], row: tuple[object, ...]) -> dict[str, JsonScalar]:
    return {name: to_json_value(value) for name, value in zip(names, row, strict=True)}
