"""Export a consistent slice of thelook_ecommerce to data/sample/<table>.parquet.

    uv run python -m scripts.export_sample --dry-run   # only the estimate (free)
    uv run python -m scripts.export_sample             # estimate, confirm, export
    uv run python -m scripts.export_sample --yes       # no confirmation prompt

The slice keeps users with MOD(id, n) = 0 (n = SAMPLE_USER_MODULUS) together with their
orders, order items and events, so joins stay complete. Anonymous events are sampled by
session; inventory keeps the sold units of the sampled items plus a slice of the rest;
products and distribution centers are kept whole. Rows are ordered by id, so a re-export of
the same data gives the same files.

Before exporting, every query is dry-run (free) and the estimated bytes are shown; the
per-query and monthly limits of src/config.py are checked before anything is billed.
"""

from __future__ import annotations

import argparse
import sys

from src.config import Settings, get_settings
from src.costs import BudgetExceededError, CostTracker, QueryTooExpensiveError, format_bytes
from src.warehouse.base import WarehouseError
from src.warehouse.bigquery import BigQueryWarehouse

SCRIPT = "export_sample"


# `{n}` is the sampling modulus, a validated positive int (see sample_queries).
SAMPLE_TEMPLATES: dict[str, str] = {
    "users": "SELECT * FROM users WHERE MOD(id, {n}) = 0 ORDER BY id",
    "orders": "SELECT * FROM orders WHERE MOD(user_id, {n}) = 0 ORDER BY order_id",
    "order_items": "SELECT * FROM order_items WHERE MOD(user_id, {n}) = 0 ORDER BY id",
    "events": (
        "SELECT * FROM events WHERE MOD(user_id, {n}) = 0 OR (user_id IS NULL AND "
        "MOD(ABS(FARM_FINGERPRINT(session_id)), {n}) = 0) ORDER BY id"
    ),
    "inventory_items": (
        "SELECT * FROM inventory_items WHERE MOD(id, {n}) = 0 OR id IN "
        "(SELECT inventory_item_id FROM order_items WHERE MOD(user_id, {n}) = 0) ORDER BY id"
    ),
    "products": "SELECT * FROM products ORDER BY id",
    "distribution_centers": "SELECT * FROM distribution_centers ORDER BY id",
}


def sample_queries(allowlist: tuple[str, ...], modulus: int) -> dict[str, str]:
    """One BigQuery query per table in the allowlist (bare names: the default dataset)."""
    if isinstance(modulus, bool) or not isinstance(modulus, int) or modulus < 1:
        raise ValueError(f"sample_user_modulus must be a positive int, got {modulus!r}")
    missing = set(allowlist) - set(SAMPLE_TEMPLATES)
    if missing:
        raise ValueError(f"No sample query for tables: {', '.join(sorted(missing))}")
    return {table: SAMPLE_TEMPLATES[table].replace("{n}", str(modulus)) for table in allowlist}


def check_total(tracker: CostTracker, total_bytes: int) -> None:
    """Each query is checked when it runs; here the whole export against the month's limit."""
    month = tracker.month_bytes()
    limit = tracker.settings.max_bytes_per_month
    if month + total_bytes > limit:
        raise BudgetExceededError(
            f"Export would exceed the monthly BigQuery limit: {format_bytes(month)} this month "
            f"+ {format_bytes(total_bytes)} > {format_bytes(limit)}."
        )


def estimate(
    warehouse: BigQueryWarehouse, tracker: CostTracker, queries: dict[str, str]
) -> dict[str, int]:
    estimates = {table: warehouse.dry_run(sql) for table, sql in queries.items()}
    print("Estimated bytes (dry-run, not billed):")
    for table, n in estimates.items():
        print(f"  {table:<22} {format_bytes(n):>10}")
    total = sum(estimates.values())
    print(
        f"  {'total':<22} {format_bytes(total):>10}  (limit per query "
        f"{format_bytes(tracker.settings.max_bytes_per_query)}; this month so far "
        f"{format_bytes(tracker.month_bytes())} of "
        f"{format_bytes(tracker.settings.max_bytes_per_month)})"
    )
    for n in estimates.values():
        tracker.check_bytes(n)
    check_total(tracker, total)
    return estimates


def export(warehouse: BigQueryWarehouse, settings: Settings, queries: dict[str, str]) -> None:
    for table, sql in queries.items():
        path = settings.sample_dir / f"{table}.parquet"
        stats = warehouse.export_parquet(sql, path, settings.export_timeout_s)
        size = format_bytes(path.stat().st_size)
        print(
            f"  {table:<22} {stats.rows:>8} rows  {size:>10} on disk  "
            f"{format_bytes(stats.bytes_processed):>10} processed"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--dry-run", action="store_true", help="only show the estimate")
    parser.add_argument("--yes", action="store_true", help="export without asking")
    args = parser.parse_args(argv)

    settings = get_settings()
    tracker = CostTracker(SCRIPT, settings)
    queries = sample_queries(settings.table_allowlist, settings.sample_user_modulus)
    try:
        warehouse = BigQueryWarehouse(settings, tracker)
        estimate(warehouse, tracker, queries)
        if args.dry_run:
            return 0
        if not args.yes and input("Export? [y/N] ").strip().lower() not in {"y", "yes", "s"}:
            print("Cancelled.")
            return 1
        print(f"Exporting to {settings.sample_dir}/ ...")
        export(warehouse, settings, queries)
    except (BudgetExceededError, QueryTooExpensiveError, WarehouseError) as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 2
    finally:
        print(tracker.report())
    return 0


if __name__ == "__main__":
    sys.exit(main())
