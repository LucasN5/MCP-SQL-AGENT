from __future__ import annotations

import pytest

from evals.compare import Match, Rows, compare, is_ordered


@pytest.mark.parametrize(
    ("expected", "actual", "match"),
    [
        ([["a", 1], ["b", 2]], [["b", 2], ["a", 1]], "exact"),  # row order
        ([["a", 1], ["b", 2]], [[1, "a"], [2, "b"]], "exact"),  # column order
        ([["a", 1], ["b", 2]], [["a", 2], ["b", 1]], "none"),  # right columns, wrong pairs
        ([["a", 1]], [["a", 7, 1]], "extra_columns"),
        ([["a", 1]], [["a"]], "none"),  # missing column
        ([["a"], ["a"], ["b"]], [["a"], ["b"], ["b"]], "none"),  # duplicates count
        ([[1]], [[1], [1]], "none"),
        ([], [], "exact"),
        ([[1]], [], "none"),
        ([[None]], [[None]], "exact"),
        ([[None]], [[0]], "none"),
        ([[1, 1]], [[1, 2]], "none"),  # one column cannot stand for two
        ([["2026-01-01"]], [["2026-01-01T00:00:00+00:00"]], "exact"),
        ([["2026-01-01"]], [["2026-01-01T10:00:00+00:00"]], "none"),
    ],
)
def test_unordered(expected: Rows, actual: Rows, match: Match) -> None:
    assert compare(expected, actual, ordered=False) == match


def test_row_order_matters_when_ordered() -> None:
    assert compare([["a", 2], ["b", 1]], [["b", 1], ["a", 2]], ordered=True) == "none"
    assert compare([["a", 2], ["b", 1]], [[2, "a"], [1, "b"]], ordered=True) == "exact"


@pytest.mark.parametrize(
    ("expected", "actual", "same"),
    [
        (10, 10.0, True),
        (0.1 + 0.2, 0.3, True),
        (123.456789, 123.46, True),
        (12.4996, 12.5, True),  # ROUND(x, 2) = 12.50
        (0.125, 0.13, True),
        (0.125, 0.12, True),
        (0.1234567, 0.1235, True),
        (0.1234567, 0.1236, False),
        (123.456, 123.0, False),  # rounded to units: too coarse
        (123.456, 123.5, False),
        (264, 263, False),
        (0.12, 12.0, False),  # percentage instead of fraction
    ],
)
def test_numbers(expected: float, actual: float, same: bool) -> None:
    assert compare([[expected]], [[actual]], ordered=False) == ("exact" if same else "none")


def test_is_ordered_looks_only_at_the_top_level() -> None:
    assert is_ordered("SELECT a FROM t ORDER BY a LIMIT 3")
    assert is_ordered("WITH x AS (SELECT a FROM t) SELECT a FROM x ORDER BY a")
    assert not is_ordered("SELECT a FROM (SELECT a FROM t ORDER BY a LIMIT 3) AS x")
    assert not is_ordered("SELECT RANK() OVER (ORDER BY a) AS r FROM t")
