"""Warehouse adapters behind one interface; pick one with make_warehouse()."""

from __future__ import annotations

from src.config import Settings
from src.costs import CostTracker
from src.warehouse.base import Warehouse


def make_warehouse(settings: Settings, tracker: CostTracker) -> Warehouse:
    """The warehouse named by settings.warehouse (env WAREHOUSE): duckdb or bigquery."""
    if settings.warehouse == "bigquery":
        from src.warehouse.bigquery import BigQueryWarehouse

        return BigQueryWarehouse(settings, tracker)
    from src.warehouse.duckdb import DuckDBWarehouse

    return DuckDBWarehouse(settings)
