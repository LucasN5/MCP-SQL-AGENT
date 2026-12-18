import datetime as dt
import decimal
import math
import uuid

import pytest

from src.warehouse.base import (
    QueryResult,
    TableInfo,
    TableSchema,
    UnknownTableError,
    Warehouse,
    to_json_value,
)


class FakeWarehouse(Warehouse):
    def list_tables(self) -> list[TableInfo]:
        return [TableInfo(name=t, description="", row_count=0) for t in self.allowlist]

    def describe_table(self, name: str) -> TableSchema:
        return TableSchema(name=self.check_table(name), description="", columns=[])

    def dry_run(self, sql: str) -> int:
        return 0

    def execute(self, sql: str, max_rows: int, timeout_s: float) -> QueryResult:
        return QueryResult(columns=[], rows=[], row_count=0, bytes_processed=0, truncated=False)


def test_tables_outside_allowlist_are_unknown() -> None:
    warehouse = FakeWarehouse(("orders", "users"))
    assert warehouse.describe_table("orders").name == "orders"
    with pytest.raises(UnknownTableError, match="Available tables: orders, users"):
        warehouse.describe_table("secret_table")


def test_interface_cannot_be_instantiated_without_methods() -> None:
    with pytest.raises(TypeError):
        Warehouse(("orders",))  # type: ignore[abstract]


def test_records_pair_columns_and_rows() -> None:
    result = QueryResult(
        columns=["state", "revenue"],
        rows=[["SP", 10.5], ["RJ", None]],
        row_count=2,
        bytes_processed=0,
        truncated=False,
    )
    assert result.records() == [
        {"state": "SP", "revenue": 10.5},
        {"state": "RJ", "revenue": None},
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (7, 7),
        (1.5, 1.5),
        (math.nan, None),
        (decimal.Decimal("12.34"), 12.34),
        (dt.date(2026, 3, 1), "2026-03-01"),
        (dt.datetime(2026, 3, 1, 12, 30, tzinfo=dt.UTC), "2026-03-01T12:30:00+00:00"),
        (dt.timedelta(minutes=2), 120.0),
        (b"\x00\x01", "AAE="),
        (uuid.UUID(int=0), "00000000-0000-0000-0000-000000000000"),
        ("texto", "texto"),
    ],
)
def test_to_json_value(value: object, expected: object) -> None:
    assert to_json_value(value) == expected
