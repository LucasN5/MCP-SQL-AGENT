"""PII masking applied to every row before it leaves the MCP server (and so the LLM).

- by column: src/guardrails/lineage.py follows the PII columns below through the query and
  says which output columns carry them, whatever their name;
- by value: any string that contains an email address is masked, whatever the column.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable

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

# Suffix DuckDB adds to a repeated name inside a subquery: first_name_1, first_name:1.
_DUPLICATE_SUFFIX = re.compile(r"[_:]\d+$")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def pii_columns(tables: Iterable[str]) -> frozenset[str]:
    """Column names to mask when these tables are read."""
    return frozenset().union(*(PII_COLUMNS.get(t, frozenset()) for t in tables))


def matches_column(name: str, columns: Collection[str]) -> bool:
    """Whether `name` is one of the (lowercase) columns, or a repeated copy of one."""
    name = name.lower()
    return name in columns or _DUPLICATE_SUFFIX.sub("", name) in columns


def mask_value(value: JsonScalar) -> JsonScalar:
    """Masked form of a PII value: text becomes MASK, numbers become null."""
    if value is None:
        return None
    return MASK if isinstance(value, str) else None


def mask_rows(
    columns: list[str], rows: list[list[JsonScalar]], personal: Collection[str]
) -> list[list[JsonScalar]]:
    """Mask the columns named in `personal` (lowercase) and emails anywhere."""
    flags = [matches_column(name, personal) for name in columns]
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
    rows = mask_rows(columns, [list(r.values()) for r in records], pii_columns(tables))
    return [dict(zip(columns, row, strict=True)) for row in rows]


def _mask_emails(value: JsonScalar) -> JsonScalar:
    if isinstance(value, str) and _EMAIL.search(value):
        return _EMAIL.sub(MASK, value)
    return value
