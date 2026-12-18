"""What both adapters say about the tables, so the LLM sees the same catalog on either one.

Types are reported in the BigQuery (standard SQL) dialect, because that is the dialect the
agent writes: `INT64`, `FLOAT64`, `STRING`, `TIMESTAMP`, ...
"""

from __future__ import annotations

import re

from sqlglot import exp
from sqlglot.errors import SqlglotError

TABLE_DESCRIPTIONS: dict[str, str] = {
    "orders": (
        "One row per order: status, item count and timestamps (created, shipped, delivered, "
        "returned). The customer is user_id."
    ),
    "order_items": (
        "One row per item sold, with sale_price (the source of revenue), status and links to "
        "the order, user, product and inventory item."
    ),
    "products": "Product catalog: name, brand, category, department, retail_price and cost.",
    "users": (
        "Customers: demographics, location and traffic source. Contains PII (names, email, "
        "address, coordinates), masked before leaving the server."
    ),
    "events": (
        "Website events per session (page views, cart, purchase), with traffic source, "
        "browser and the URI visited."
    ),
    "inventory_items": (
        "Units of stock: product snapshot, cost, when each unit was received and sold, and "
        "the distribution center that holds it."
    ),
    "distribution_centers": "Warehouses that ship the products, with their coordinates.",
}

# Geography columns travel as WKT text in the local sample (DuckDB has no GEOGRAPHY type
# without the spatial extension); the catalog keeps reporting them as GEOGRAPHY.
GEOGRAPHY_COLUMNS: frozenset[str] = frozenset({"user_geom", "distribution_center_geom"})

_PARAMETERS = re.compile(r"\(\s*\d+\s*(,\s*\d+\s*)?\)$")


def table_description(name: str) -> str:
    return TABLE_DESCRIPTIONS.get(name, "")


def normalize_type(type_name: str, dialect: str) -> str:
    """Column type in any dialect -> its BigQuery standard SQL name, without parameters."""
    try:
        bigquery = exp.DataType.build(type_name, dialect=dialect).sql("bigquery")
    except (SqlglotError, ValueError):  # unknown to sqlglot: keep the warehouse's own name
        bigquery = type_name
    return _PARAMETERS.sub("", bigquery).upper()
