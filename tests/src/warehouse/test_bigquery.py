"""BigQuery adapter against a fake client: no network, no credentials."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, cast

import pytest
from google.api_core import exceptions as api_exceptions
from google.cloud import bigquery
from google.cloud.bigquery.table import Row
from pydantic import SecretStr

from src.config import Settings
from src.costs import BudgetExceededError, CostTracker, QueryTooExpensiveError
from src.warehouse.base import (
    QueryExecutionError,
    QueryTimeoutError,
    UnknownTableError,
    WarehouseUnavailableError,
)
from src.warehouse.bigquery import BigQueryWarehouse, make_bigquery_client

SCHEMA = [bigquery.SchemaField("state", "STRING"), bigquery.SchemaField("n", "INTEGER")]
ROWS = [Row(("SP", 3), {"state": 0, "n": 1}), Row(("RJ", 2), {"state": 0, "n": 1})]


def api_error(
    cls: type[api_exceptions.GoogleAPICallError], message: str, reason: str | None = None
) -> Exception:
    errors = [{"reason": reason}] if reason else []
    return cls(message, errors=errors)


@dataclass
class FakeResult:
    rows: list[Row]
    schema: list[bigquery.SchemaField] = field(default_factory=lambda: SCHEMA)

    def __iter__(self) -> Iterator[Row]:
        return iter(self.rows)


@dataclass
class FakeJob:
    total_bytes_processed: int | None
    rows: list[Row] = field(default_factory=lambda: ROWS)
    error: Exception | None = None
    cancelled: bool = False
    result_kwargs: dict[str, Any] = field(default_factory=dict)

    def result(self, **kwargs: Any) -> FakeResult:
        self.result_kwargs = kwargs
        if self.error is not None:
            raise self.error
        return FakeResult(self.rows[: kwargs.get("max_results")])

    def cancel(self) -> bool:
        self.cancelled = True
        return True


@dataclass
class FakeClient:
    estimate: int = 1_000
    processed: int = 900
    rows: list[Row] = field(default_factory=lambda: ROWS)
    dry_run_error: Exception | None = None
    run_error: Exception | None = None
    configs: list[bigquery.QueryJobConfig] = field(default_factory=list)
    jobs: list[FakeJob] = field(default_factory=list)

    def query(self, sql: str, job_config: bigquery.QueryJobConfig, **_: Any) -> FakeJob:
        self.configs.append(job_config)
        if job_config.dry_run:
            if self.dry_run_error is not None:
                raise self.dry_run_error
            return FakeJob(self.estimate)
        job = FakeJob(self.processed, self.rows, self.run_error)
        self.jobs.append(job)
        return job

    def get_table(self, table_id: str) -> bigquery.Table:
        table = bigquery.Table(
            table_id.replace("bigquery-public-data", "proj"),
            schema=[*SCHEMA, bigquery.SchemaField("geom", "GEOGRAPHY")],
        )
        table._properties["numRows"] = "42"
        return table

    def list_rows(self, table: bigquery.Table, max_results: int) -> list[Row]:
        return self.rows[:max_results]


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def settings_bq(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "table_allowlist": ("orders", "users"),
            "max_bytes_per_query": 10_000,
            "max_bytes_per_month": 100_000,
        }
    )


@pytest.fixture
def tracker(settings_bq: Settings) -> CostTracker:
    return CostTracker("test", settings_bq)


@pytest.fixture
def warehouse(settings_bq: Settings, tracker: CostTracker, client: FakeClient) -> BigQueryWarehouse:
    return BigQueryWarehouse(settings_bq, tracker, cast(bigquery.Client, client))


def test_execute_dry_runs_then_runs_with_hard_limits(
    warehouse: BigQueryWarehouse, client: FakeClient, settings_bq: Settings
) -> None:
    result = warehouse.execute("SELECT state, n FROM orders", max_rows=10, timeout_s=7)

    dry, real = client.configs
    assert dry.dry_run and not dry.use_query_cache
    assert not real.dry_run
    assert real.maximum_bytes_billed == settings_bq.max_bytes_per_query
    assert int(real.job_timeout_ms) == 7000
    for config in (dry, real):
        assert config.default_dataset is not None
        assert config.default_dataset.dataset_id == "thelook_ecommerce"
        assert config.default_dataset.project == "bigquery-public-data"

    assert result.columns == ["state", "n"]
    assert result.rows == [["SP", 3], ["RJ", 2]]
    assert result.bytes_processed == 900
    assert not result.truncated


def test_execute_records_bytes_in_ledger(
    warehouse: BigQueryWarehouse, tracker: CostTracker, settings_bq: Settings
) -> None:
    warehouse.execute("SELECT 1", 10, 5)
    entries = [json.loads(line) for line in settings_bq.cost_ledger_path.read_text().splitlines()]
    assert entries == [
        entries[0] | {"model": "bigquery", "cost_usd": 0, "bytes_processed": 900, "input_tokens": 0}
    ]
    assert tracker.run_bytes == 900


def test_execute_truncates(warehouse: BigQueryWarehouse, client: FakeClient) -> None:
    result = warehouse.execute("SELECT state, n FROM orders", max_rows=1, timeout_s=5)
    assert result.rows == [["SP", 3]]
    assert result.row_count == 1
    assert result.truncated
    assert client.jobs[0].result_kwargs["max_results"] == 2


def test_expensive_query_never_runs(warehouse: BigQueryWarehouse, client: FakeClient) -> None:
    client.estimate = 10_001
    with pytest.raises(QueryTooExpensiveError):
        warehouse.execute("SELECT * FROM events", 10, 5)
    assert client.jobs == []
    assert len(client.configs) == 1


def test_monthly_limit_blocks_before_running(
    warehouse: BigQueryWarehouse, client: FakeClient, tracker: CostTracker
) -> None:
    tracker.record_bigquery(95_000)
    client.estimate = 6_000
    with pytest.raises(BudgetExceededError, match="MAX_BYTES_PER_MONTH"):
        warehouse.execute("SELECT 1", 10, 5)
    assert client.jobs == []


def test_bytes_billed_limit_from_bigquery(warehouse: BigQueryWarehouse, client: FakeClient) -> None:
    client.run_error = api_error(
        api_exceptions.BadRequest,
        "Query exceeded limit for bytes billed",
        "bytesBilledLimitExceeded",
    )
    with pytest.raises(QueryTooExpensiveError, match="bytes billed"):
        warehouse.execute("SELECT 1", 10, 5)


def test_bad_sql_is_an_execution_error_with_plain_message(
    warehouse: BigQueryWarehouse, client: FakeClient
) -> None:
    client.dry_run_error = api_error(
        api_exceptions.BadRequest, "Unrecognized name: no_col at [1:8]", "invalidQuery"
    )
    with pytest.raises(QueryExecutionError) as excinfo:
        warehouse.execute("SELECT no_col FROM orders", 10, 5)
    assert str(excinfo.value) == "Unrecognized name: no_col at [1:8]"
    assert excinfo.value.__cause__ is None


def test_timeout_cancels_job_and_records_estimate(
    warehouse: BigQueryWarehouse, client: FakeClient, tracker: CostTracker
) -> None:
    client.run_error = TimeoutError()
    with pytest.raises(QueryTimeoutError):
        warehouse.execute("SELECT 1", 10, 5)
    assert client.jobs[0].cancelled
    assert tracker.run_bytes == client.estimate


@pytest.mark.parametrize(
    "error",
    [
        api_error(api_exceptions.Forbidden, "Access Denied"),
        api_error(api_exceptions.ServiceUnavailable, "down"),
    ],
)
def test_access_and_outage_errors_mean_unavailable(
    warehouse: BigQueryWarehouse, client: FakeClient, error: Exception
) -> None:
    client.dry_run_error = error
    with pytest.raises(WarehouseUnavailableError):
        warehouse.execute("SELECT 1", 10, 5)


def test_list_tables_uses_metadata(warehouse: BigQueryWarehouse, client: FakeClient) -> None:
    tables = warehouse.list_tables()
    assert [(t.name, t.row_count) for t in tables] == [("orders", 42), ("users", 42)]
    assert client.configs == []  # metadata only: no query job, nothing billed


def test_describe_table_normalizes_types(warehouse: BigQueryWarehouse) -> None:
    schema = warehouse.describe_table("orders")
    assert [(c.name, c.type) for c in schema.columns] == [
        ("state", "STRING"),
        ("n", "INT64"),
        ("geom", "GEOGRAPHY"),
    ]
    assert schema.sample_rows == [{"state": "SP", "n": 3}, {"state": "RJ", "n": 2}]
    with pytest.raises(UnknownTableError):
        warehouse.describe_table("secrets")


def test_client_needs_credentials(settings: Settings) -> None:
    with pytest.raises(WarehouseUnavailableError, match="GCP_SA_KEY_JSON"):
        make_bigquery_client(settings.model_copy(update={"gcp_project_id": None}))


def test_invalid_key_json_is_not_echoed(settings: Settings) -> None:
    broken_json = '{"private_key": "-----BEGIN SECRET'
    broken = settings.model_copy(
        update={"gcp_project_id": "p", "gcp_sa_key_json": SecretStr(broken_json)}
    )
    with pytest.raises(WarehouseUnavailableError) as excinfo:
        make_bigquery_client(broken)
    assert "SECRET" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__
