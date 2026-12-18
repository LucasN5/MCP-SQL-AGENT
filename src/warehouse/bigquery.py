"""BigQuery adapter: the only module in the project that uses the BigQuery client.

Every query is protected in the same order, so no path skips a step:
1. dry-run (free) for the bytes it would process;
2. CostTracker.check_bytes: above max_bytes_per_query -> QueryTooExpensiveError, above the
   month's max_bytes_per_month -> BudgetExceededError;
3. the real job always carries maximum_bytes_billed and a job timeout;
4. the bytes are recorded in the ledger (model "bigquery", cost_usd 0).

Credentials come from GCP_SA_KEY_JSON as a string (from_service_account_info): the JSON is
never written to disk nor logged. Metadata (schema, row counts, sample rows) is read through
the tables API, which is not billed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from google.api_core import exceptions as api_exceptions
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery
from google.oauth2 import service_account
from pydantic import BaseModel

from src.config import Settings
from src.costs import CostTracker, QueryTooExpensiveError
from src.warehouse.base import (
    ColumnInfo,
    QueryExecutionError,
    QueryResult,
    QueryTimeoutError,
    TableInfo,
    TableSchema,
    Warehouse,
    WarehouseUnavailableError,
    to_json_value,
)
from src.warehouse.catalog import normalize_type, table_description

BIGQUERY_SCOPES = ("https://www.googleapis.com/auth/bigquery",)

_UNAVAILABLE = (
    api_exceptions.Forbidden,
    api_exceptions.Unauthorized,
    api_exceptions.TooManyRequests,
    api_exceptions.ServerError,
    api_exceptions.RetryError,
    GoogleAuthError,
    ConnectionError,
)


class ExportedTable(BaseModel):
    rows: int
    bytes_processed: int


def make_bigquery_client(settings: Settings) -> bigquery.Client:
    """Client authenticated with the service account held in GCP_SA_KEY_JSON."""
    if not settings.gcp_project_id or settings.gcp_sa_key_json is None:
        raise WarehouseUnavailableError(
            "BigQuery credentials missing: set GCP_PROJECT_ID and GCP_SA_KEY_JSON."
        )
    try:
        info = json.loads(settings.gcp_sa_key_json.get_secret_value())
    except json.JSONDecodeError:
        # `from None`: the decode error keeps the document, which holds the private key.
        raise WarehouseUnavailableError("GCP_SA_KEY_JSON is not valid JSON.") from None
    credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
        info, scopes=BIGQUERY_SCOPES
    )
    return bigquery.Client(
        project=settings.gcp_project_id,
        credentials=credentials,
        location=settings.bigquery_location,
    )


class BigQueryWarehouse(Warehouse):
    def __init__(
        self, settings: Settings, tracker: CostTracker, client: bigquery.Client | None = None
    ) -> None:
        super().__init__(settings.table_allowlist)
        self.settings = settings
        self.tracker = tracker
        self._client = client if client is not None else make_bigquery_client(settings)

    # Metadata (tables API, not billed) ---------------------------------------------------

    def _table(self, name: str) -> bigquery.Table:
        with _translate_errors():
            return self._client.get_table(f"{self.settings.bigquery_dataset}.{name}")

    def list_tables(self) -> list[TableInfo]:
        return [
            TableInfo(
                name=name,
                description=table_description(name),
                row_count=self._table(name).num_rows or 0,
            )
            for name in self.allowlist
        ]

    def describe_table(self, name: str) -> TableSchema:
        table = self._table(self.check_table(name))
        columns = [
            ColumnInfo(
                name=field.name,
                type=normalize_type(field.field_type, "bigquery"),
                description=field.description or "",
            )
            for field in table.schema
        ]
        with _translate_errors():
            rows = self._client.list_rows(table, max_results=self.settings.describe_sample_rows)
            sample = [{k: to_json_value(v) for k, v in row.items()} for row in rows]
        return TableSchema(
            name=name,
            description=table_description(name),
            columns=columns,
            sample_rows=sample,
        )

    # Queries -----------------------------------------------------------------------------

    def _job_config(self, **kwargs: Any) -> bigquery.QueryJobConfig:
        return bigquery.QueryJobConfig(default_dataset=self.settings.bigquery_dataset, **kwargs)

    def dry_run(self, sql: str) -> int:
        config = self._job_config(dry_run=True, use_query_cache=False)
        with _translate_errors():
            job = self._client.query(sql, job_config=config)
        return job.total_bytes_processed or 0

    def _start(self, sql: str, timeout_s: float) -> tuple[bigquery.QueryJob, int]:
        """Dry-run, check the byte limits, then start the job with its hard limits."""
        estimated = self.dry_run(sql)
        self.tracker.check_bytes(estimated)
        config = self._job_config(
            maximum_bytes_billed=self.settings.max_bytes_per_query,
            job_timeout_ms=int(timeout_s * 1000),
        )
        with _translate_errors():
            return self._client.query(sql, job_config=config, timeout=timeout_s), estimated

    @contextmanager
    def _recording(self, job: bigquery.QueryJob, estimated: int) -> Iterator[None]:
        """Record the job's bytes; if it did not finish, the dry-run estimate (conservative)."""
        try:
            with _translate_errors(job):
                yield
        except BaseException:
            self.tracker.record_bigquery(estimated)
            raise
        self.tracker.record_bigquery(job.total_bytes_processed or 0)

    def execute(self, sql: str, max_rows: int, timeout_s: float) -> QueryResult:
        job, estimated = self._start(sql, timeout_s)
        with self._recording(job, estimated):
            result = job.result(timeout=timeout_s, page_size=max_rows + 1, max_results=max_rows + 1)
            columns = [field.name for field in result.schema]
            rows = [[to_json_value(v) for v in row.values()] for row in result]
        return QueryResult(
            columns=columns,
            rows=rows[:max_rows],
            row_count=min(len(rows), max_rows),
            bytes_processed=job.total_bytes_processed or 0,
            truncated=len(rows) > max_rows,
        )

    def export_parquet(self, sql: str, path: Path, timeout_s: float) -> ExportedTable:
        """Run a query without a row limit and write the whole result to a Parquet file.

        For scripts/export_sample.py only. pyarrow is a dev dependency, so it is imported here.
        """
        import pyarrow.parquet as pq  # type: ignore[import-untyped]  # no stubs

        job, estimated = self._start(sql, timeout_s)
        with self._recording(job, estimated):
            table = job.result(timeout=timeout_s).to_arrow(create_bqstorage_client=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, path, compression="zstd")
        return ExportedTable(rows=table.num_rows, bytes_processed=job.total_bytes_processed or 0)


@contextmanager
def _translate_errors(job: bigquery.QueryJob | None = None) -> Iterator[None]:
    """BigQuery/transport exceptions -> warehouse errors, with the API message only."""
    try:
        yield
    except (TimeoutError, api_exceptions.DeadlineExceeded):
        if job is not None:
            job.cancel()
        raise QueryTimeoutError("Query exceeded the time limit and was cancelled.") from None
    except api_exceptions.GoogleAPICallError as e:
        reasons = {str(err.get("reason")) for err in (e.errors or [])}
        if "bytesBilledLimitExceeded" in reasons:
            raise QueryTooExpensiveError(e.message) from None
        if isinstance(e, _UNAVAILABLE):
            raise WarehouseUnavailableError(e.message) from None
        raise QueryExecutionError(e.message) from None
    except _UNAVAILABLE as e:
        raise WarehouseUnavailableError(f"BigQuery unavailable: {type(e).__name__}") from None
