"""Execution accuracy by code: does the agent's result hold the reference's values?

Column names and column order never matter. Row order matters only when the reference has a
top-level ORDER BY. Numbers match within float noise, or when the agent rounded the value to
two or more decimals. Two levels:
- "exact": same rows and the same number of columns;
- "extra_columns": every reference column is there, plus others (e.g. a count next to the
  requested rate). Reported apart, so the strict metric stays strict.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Literal

import sqlglot
from sqlglot import exp

from src.warehouse.base import JsonScalar

Match = Literal["exact", "extra_columns", "none"]
Rows = Sequence[Sequence[JsonScalar]]

_MIDNIGHT = re.compile(r"^(\d{4}-\d{2}-\d{2})T00:00:00(\+00:00)?$")
_MIN_DECIMALS = 2


def is_ordered(reference_sql: str) -> bool:
    tree = sqlglot.parse_one(reference_sql, read="bigquery")
    return isinstance(tree, exp.Query) and tree.args.get("order") is not None


def compare(expected: Rows, actual: Rows, *, ordered: bool) -> Match:
    if len(expected) != len(actual):
        return "none"
    if not expected:
        return "exact"
    width, actual_width = len(expected[0]), len(actual[0])
    if actual_width < width or not _match_columns(expected, actual, ordered, []):
        return "none"
    return "exact" if actual_width == width else "extra_columns"


def _match_columns(expected: Rows, actual: Rows, ordered: bool, chosen: list[int]) -> bool:
    """Backtracking: map each expected column to a distinct actual one, pruning by prefix."""
    if chosen and not _same_rows(expected, actual, ordered, chosen):
        return False
    if len(chosen) == len(expected[0]):
        return True
    return any(
        _match_columns(expected, actual, ordered, [*chosen, column])
        for column in range(len(actual[0]))
        if column not in chosen
    )


def _same_rows(expected: Rows, actual: Rows, ordered: bool, columns: list[int]) -> bool:
    """Compare the first len(columns) expected columns with these columns of the result."""
    left = [row[: len(columns)] for row in expected]
    right = [[row[c] for c in columns] for row in actual]
    if ordered:
        return all(_same_row(a, b) for a, b in zip(left, right, strict=True))
    for row in left:
        found = next((i for i, other in enumerate(right) if _same_row(row, other)), None)
        if found is None:
            return False
        right.pop(found)
    return True


def _same_row(expected: Sequence[JsonScalar], actual: Sequence[JsonScalar]) -> bool:
    return all(_same_value(a, b) for a, b in zip(expected, actual, strict=True))


def _same_value(expected: JsonScalar, actual: JsonScalar) -> bool:
    if _is_number(expected) and _is_number(actual):
        return _same_number(float(expected or 0), float(actual or 0))
    if isinstance(expected, str) and isinstance(actual, str):
        return _MIDNIGHT.sub(r"\1", expected) == _MIDNIGHT.sub(r"\1", actual)
    return type(expected) is type(actual) and expected == actual


def _is_number(value: JsonScalar) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _same_number(expected: float, actual: float) -> bool:
    if math.isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-9):
        return True
    if expected.is_integer():  # a count is never "rounded"
        return False
    _, _, decimals = repr(actual).partition(".")
    if "e" in decimals:
        return False
    # Half a unit in the last place kept, so both rounding modes (half up, half even) match.
    unit = 10.0 ** -max(_MIN_DECIMALS, len(decimals))
    return abs(expected - actual) <= unit / 2 + 1e-9
