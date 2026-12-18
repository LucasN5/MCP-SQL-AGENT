"""Warehouse interface: every warehouse access in the project goes through it.

Adapters: src/warehouse/duckdb.py (local sample, tests and CI) and src/warehouse/bigquery.py
(the only module allowed to use the BigQuery client). SQL is always written in the BigQuery
dialect, with bare table names from the allowlist (`orders`, `users`, ...); each adapter maps
them to its own storage.

Values in results are JSON-ready (dates as ISO strings, decimals as floats), so they can go
to the LLM, the MCP client and the API without further conversion. PII masking is not done
here: it belongs to src/guardrails/pii.py, applied by the callers.
"""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import math
import uuid
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

JsonScalar = str | int | float | bool | None


class TableInfo(BaseModel):
    name: str
    description: str
    row_count: int


class ColumnInfo(BaseModel):
    name: str
    type: str
    description: str = ""


class TableSchema(BaseModel):
    name: str
    description: str
    columns: list[ColumnInfo]
    sample_rows: list[dict[str, JsonScalar]] = Field(default_factory=list)


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[list[JsonScalar]]
    row_count: int
    bytes_processed: int
    truncated: bool

    def records(self) -> list[dict[str, JsonScalar]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]


class WarehouseError(RuntimeError):
    """Base of the warehouse errors; the MCP layer maps each to a stable error code."""


class WarehouseUnavailableError(WarehouseError):
    """Credentials missing, network down or the service refused the request."""


class QueryTimeoutError(WarehouseError):
    pass


class UnknownTableError(WarehouseError):
    pass


class QueryExecutionError(WarehouseError):
    """The query reached the warehouse and failed (bad column, type error, ...)."""


class Warehouse(ABC):
    """Read-only access to the e-commerce tables in the allowlist."""

    def __init__(self, allowlist: tuple[str, ...]) -> None:
        self.allowlist = allowlist

    def check_table(self, name: str) -> str:
        if name not in self.allowlist:
            raise UnknownTableError(
                f"Unknown table {name!r}. Available tables: {', '.join(self.allowlist)}"
            )
        return name

    @abstractmethod
    def list_tables(self) -> list[TableInfo]: ...

    @abstractmethod
    def describe_table(self, name: str) -> TableSchema: ...

    @abstractmethod
    def dry_run(self, sql: str) -> int:
        """Bytes the query would process (0 for a local warehouse), without running it."""

    @abstractmethod
    def execute(self, sql: str, max_rows: int, timeout_s: float) -> QueryResult:
        """Run an already-validated SELECT; return at most `max_rows` rows."""


def to_json_value(value: Any) -> JsonScalar:
    """Warehouse value -> JSON scalar (nested values become their string form)."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value)
