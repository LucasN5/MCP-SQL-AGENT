"""The MCP tools as plain functions: guardrails, warehouse, PII masking and error mapping.

Public contract (consumed by project 3; never rename or remove tools, fields or codes):
- list_tables() -> list[TableInfo]
- describe_table(table) -> TableSchema (3 sample rows, PII masked)
- run_query(sql) -> QueryResult (only SQL accepted by src/guardrails/sql.py runs)
- get_business_glossary(term) -> GlossaryEntry | None

Every failure becomes a ToolCallError with a stable code and a message safe to show to the
LLM; never a stack trace. Each call opens a span with sql.tool, sql.blocked,
sql.bytes_processed and sql.cost_usd (child of the caller's trace, when one is given).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal

from opentelemetry import trace
from opentelemetry.trace import Span, StatusCode
from pydantic import BaseModel

from src.config import Settings
from src.costs import BudgetExceededError, CostTracker, QueryTooExpensiveError
from src.glossary import Glossary, GlossaryEntry
from src.guardrails.injection import neutralize
from src.guardrails.pii import mask_records, mask_rows
from src.guardrails.sql import GuardrailBlockedError, validate_sql
from src.warehouse import make_warehouse
from src.warehouse.base import (
    QueryExecutionError,
    QueryResult,
    QueryTimeoutError,
    TableInfo,
    TableSchema,
    UnknownTableError,
    Warehouse,
    WarehouseUnavailableError,
)

ErrorCode = Literal[
    "budget_exceeded",
    "guardrail_blocked",
    "query_too_expensive",
    "timeout",
    "warehouse_unavailable",
    "query_failed",
    "internal_error",
]


logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)


class ToolErrorInfo(BaseModel):
    """Structured error of a tool call (MCP result with isError=true)."""

    code: ErrorCode
    message: str


class ToolCallError(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.info = ToolErrorInfo(code=code, message=message)


_ERROR_CODES: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (GuardrailBlockedError, "guardrail_blocked"),
    (UnknownTableError, "guardrail_blocked"),
    (QueryTooExpensiveError, "query_too_expensive"),
    (BudgetExceededError, "budget_exceeded"),
    (QueryTimeoutError, "timeout"),
    (WarehouseUnavailableError, "warehouse_unavailable"),
    (QueryExecutionError, "query_failed"),
)


def to_failure(exc: Exception) -> ToolCallError:
    if isinstance(exc, ToolCallError):
        return exc
    for kind, code in _ERROR_CODES:
        if isinstance(exc, kind):
            return ToolCallError(code, str(exc))
    # Unexpected: log the traceback on the server (stderr), tell the caller nothing internal.
    logger.exception("Unexpected error in MCP tool")
    return ToolCallError("internal_error", "Internal error in the SQL server. Try again later.")


class ToolService:
    """State shared by the tools: settings, cost tracker, warehouse (lazy) and glossary."""

    def __init__(
        self,
        settings: Settings,
        tracker: CostTracker | None = None,
        warehouse: Warehouse | None = None,
        glossary: Glossary | None = None,
    ) -> None:
        self.settings = settings
        self.tracker = tracker or CostTracker("mcp_server", settings)
        self._warehouse = warehouse
        self._glossary = glossary

    @property
    def warehouse(self) -> Warehouse:
        # Created on first use: a missing credential becomes `warehouse_unavailable` for the
        # call, instead of a server that does not start.
        if self._warehouse is None:
            self._warehouse = make_warehouse(self.settings, self.tracker)
        return self._warehouse

    @property
    def glossary(self) -> Glossary:
        if self._glossary is None:
            self._glossary = Glossary.load(self.settings.glossary_path)
        return self._glossary

    # Tools -------------------------------------------------------------------------------

    def list_tables(self) -> list[TableInfo]:
        return _traced("list_tables", lambda: self.warehouse.list_tables())

    def describe_table(self, table: str) -> TableSchema:
        def run() -> TableSchema:
            schema = self.warehouse.describe_table(table.strip().lower())
            masked = mask_records(schema.sample_rows, [schema.name])
            rows = [{k: neutralize(v) for k, v in record.items()} for record in masked]
            return schema.model_copy(update={"sample_rows": rows})

        return _traced("describe_table", run)

    def run_query(self, sql: str) -> QueryResult:
        def run() -> QueryResult:
            s = self.settings
            validated = validate_sql(
                sql,
                allowlist=s.table_allowlist,
                dataset=s.bigquery_dataset,
                max_rows=s.max_rows,
                max_chars=s.max_sql_chars,
            )
            result = self.warehouse.execute(validated.sql, s.max_rows, s.query_timeout_s)
            masked = mask_rows(result.columns, result.rows, validated.personal_columns)
            rows = [[neutralize(v) for v in row] for row in masked]
            return result.model_copy(update={"rows": rows})

        return _traced("run_query", run)

    def get_business_glossary(self, term: str) -> GlossaryEntry | None:
        return _traced("get_business_glossary", lambda: self.glossary.lookup(term))


def _traced[T](tool: str, run: Callable[[], T]) -> T:
    """Run a tool inside its span; any exception leaves as a ToolCallError."""
    with _tracer.start_as_current_span(f"tool {tool}", attributes={"sql.tool": tool}) as span:
        try:
            result = run()
        except Exception as exc:
            failure = to_failure(exc)
            _set_outcome(span, blocked=failure.info.code == "guardrail_blocked", bytes_=0)
            span.set_attribute("sql.error_code", failure.info.code)
            span.set_status(StatusCode.ERROR, failure.info.code)
            raise failure from None
        bytes_ = result.bytes_processed if isinstance(result, QueryResult) else 0
        _set_outcome(span, blocked=False, bytes_=bytes_)
        return result


def _set_outcome(span: Span, *, blocked: bool, bytes_: int) -> None:
    span.set_attribute("sql.blocked", blocked)
    span.set_attribute("sql.bytes_processed", bytes_)
    # The Sandbox bills no money for bytes, and these tools call no LLM.
    span.set_attribute("sql.cost_usd", 0.0)
