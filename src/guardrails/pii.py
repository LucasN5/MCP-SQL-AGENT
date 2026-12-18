"""PII masking applied to every row before it leaves the MCP server (and so the LLM).

Phase 1 baseline, deliberately simple:
- by column: the PII columns of each table (names, email, address, postal code,
  coordinates, IP) are masked whenever that table takes part in the query;
- by value: any string that contains an email address is masked, whatever the column.

Known gap, closed in phase 4: a PII column renamed or transformed in the query
(`first_name AS x`, `CONCAT(first_name, '')`) escapes the column rule; only emails are
caught by value. Phase 4 adds column lineage (sqlglot) and the adversarial set.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from src.warehouse.base import JsonScalar

MASK = "***"

PII_COLUMNS: dict[str, frozenset[str]] = {
    "users": frozenset(
        {
            "first_name",
            "last_name",
            "email",
            "street_address",
            "postal_code",
            "latitude",
            "longitude",
            "user_geom",
        }
    ),
    "events": frozenset({"ip_address", "postal_code"}),
}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def pii_columns(tables: Iterable[str]) -> frozenset[str]:
    """Column names to mask when these tables are read."""
    return frozenset().union(*(PII_COLUMNS.get(t, frozenset()) for t in tables))


def mask_value(value: JsonScalar) -> JsonScalar:
    """Masked form of a PII value: text becomes MASK, numbers become null."""
    if value is None:
        return None
    return MASK if isinstance(value, str) else None


def mask_rows(
    columns: list[str], rows: list[list[JsonScalar]], tables: Iterable[str]
) -> list[list[JsonScalar]]:
    sensitive = pii_columns(tables)
    flags = [name.lower() in sensitive for name in columns]
    return [
        [mask_value(v) if flag else _mask_emails(v) for v, flag in zip(row, flags, strict=True)]
        for row in rows
    ]


def mask_records(
    records: list[dict[str, JsonScalar]], tables: Iterable[str]
) -> list[dict[str, JsonScalar]]:
    if not records:
        return []
    columns = list(records[0])
    rows = mask_rows(columns, [list(r.values()) for r in records], tables)
    return [dict(zip(columns, row, strict=True)) for row in rows]


def _mask_emails(value: JsonScalar) -> JsonScalar:
    if isinstance(value, str) and _EMAIL.search(value):
        return _EMAIL.sub(MASK, value)
    return value
