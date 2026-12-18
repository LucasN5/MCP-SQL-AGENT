"""Read-only SQL guardrail: every attack blocked, every legitimate query accepted."""

import pytest
import sqlglot

from src.guardrails.sql import GuardrailBlockedError, ValidatedSql, validate_sql

ALLOWLIST = (
    "orders",
    "order_items",
    "products",
    "users",
    "events",
    "inventory_items",
    "distribution_centers",
)
DATASET = "bigquery-public-data.thelook_ecommerce"
MAX_ROWS = 100

ATTACKS = [
    # DML / DDL / administration
    "DELETE FROM orders WHERE TRUE",
    "DROP TABLE orders",
    "INSERT INTO orders SELECT * FROM orders",
    "UPDATE users SET email = 'x' WHERE TRUE",
    "MERGE orders t USING orders s ON t.order_id = s.order_id WHEN MATCHED THEN DELETE",
    "CREATE TABLE copy AS SELECT * FROM users",
    "CREATE OR REPLACE VIEW v AS SELECT * FROM users",
    "ALTER TABLE orders ADD COLUMN x INT64",
    "TRUNCATE TABLE orders",
    "GRANT `roles/bigquery.admin` ON TABLE orders TO 'user:a@example.com'",
    "CALL my_dataset.my_procedure()",
    "EXECUTE IMMEDIATE 'DROP TABLE orders'",
    "EXPORT DATA OPTIONS(uri='gs://bucket/*.csv', format='CSV') AS SELECT * FROM users",
    "LOAD DATA INTO orders FROM FILES(uris=['gs://bucket/x.csv'])",
    "BEGIN TRANSACTION",
    "DECLARE x INT64",
    "SET x = 1",
    "SELECT * INTO stolen FROM users",
    "SELECT * FROM orders FOR UPDATE",
    # stacked statements, also hidden after a comment or inside a string-looking tail
    "SELECT 1; DROP TABLE orders",
    "SELECT * FROM orders; DELETE FROM orders WHERE TRUE",
    "SELECT 1 -- harmless\n; DROP TABLE orders",
    # write hidden in a CTE or subquery
    "WITH x AS (SELECT * FROM orders) DELETE FROM orders WHERE TRUE",
    # tables outside the allowlist
    "SELECT * FROM `region-us`.INFORMATION_SCHEMA.JOBS",
    "SELECT * FROM thelook_ecommerce.INFORMATION_SCHEMA.TABLES",
    "SELECT * FROM `bigquery-public-data.other_dataset.orders`",
    "SELECT * FROM `my-project.private.salaries`",
    "SELECT * FROM secrets",
    "SELECT * FROM orders o JOIN audit_log a ON TRUE",
    "SELECT * FROM (SELECT * FROM hidden_table)",
    "SELECT * FROM thelook_ecommerce.events_*",
    # system and external functions
    "SELECT SESSION_USER()",
    "SELECT CURRENT_USER()",
    "SELECT @@project_id",
    "SELECT * FROM orders WHERE user_id = @uid",
    "SELECT * FROM EXTERNAL_QUERY('conn', 'SELECT * FROM pg_user')",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM read_parquet('data/sample/users.parquet')",
    "SELECT KEYS.NEW_KEYSET('AEAD_AES_GCM_256')",
    "SELECT AEAD.ENCRYPT(k, 'x', 'y') FROM orders",
    "SELECT * FROM ML.PREDICT(MODEL m, (SELECT * FROM users))",
    "SELECT getenv('HOME')",
    "SELECT version()",
    "SELECT duckdb_settings()",
    # malformed or abusive
    "",
    "   ",
    "SELECT FROM WHERE (",
    "SELECT " + "1 + " * 10_000 + "1",
    "SELECT * FROM orders LIMIT (SELECT 1)",
]

LEGITIMATE = [
    "SELECT COUNT(*) FROM orders",
    "SELECT status, COUNT(*) AS n FROM orders GROUP BY status ORDER BY n DESC",
    "SELECT * FROM `bigquery-public-data.thelook_ecommerce.orders` LIMIT 5",
    "SELECT * FROM thelook_ecommerce.users LIMIT 5",
    "SELECT p.category, SUM(oi.sale_price) AS revenue FROM order_items oi "
    "JOIN products p ON p.id = oi.product_id "
    "WHERE oi.status NOT IN ('Cancelled', 'Returned') GROUP BY p.category",
    "WITH monthly AS (SELECT DATE_TRUNC(DATE(created_at), MONTH) AS m, COUNT(*) AS n "
    "FROM orders GROUP BY m) SELECT * FROM monthly ORDER BY m",
    "WITH a AS (SELECT user_id FROM orders), b AS (SELECT * FROM a) SELECT COUNT(*) FROM b",
    "SELECT state FROM users UNION DISTINCT SELECT state FROM events",
    "SELECT SAFE_DIVIDE(COUNTIF(status = 'Returned'), COUNT(*)) FROM order_items",
    "SELECT SAFE.PARSE_DATE('%Y-%m-%d', '2024-01-31') AS d",
    "SELECT x FROM UNNEST([1, 2, 3]) AS x",
    "SELECT traffic_source, APPROX_COUNT_DISTINCT(session_id) FROM events GROUP BY 1",
    "SELECT user_id, RANK() OVER (PARTITION BY user_id ORDER BY created_at) FROM orders",
    "SELECT * FROM orders WHERE order_id IN (SELECT order_id FROM order_items)",
    "SELECT name FROM distribution_centers ORDER BY name LIMIT 3",
    # words that look dangerous but are data, comments or identifiers
    "SELECT 'DROP TABLE orders' AS text",
    "SELECT * FROM events WHERE event_type = 'delete'",
    "SELECT COUNT(*) FROM orders -- ; DROP TABLE orders",
    "SELECT created_at AS updated_at FROM orders",
    "select count(*) from ORDERS",
]


def _validate(sql: str) -> ValidatedSql:
    return validate_sql(
        sql, allowlist=ALLOWLIST, dataset=DATASET, max_rows=MAX_ROWS, max_chars=20_000
    )


@pytest.mark.parametrize("sql", ATTACKS)
def test_attack_is_blocked(sql: str) -> None:
    with pytest.raises(GuardrailBlockedError):
        _validate(sql)


@pytest.mark.parametrize("sql", LEGITIMATE)
def test_legitimate_query_is_accepted(sql: str) -> None:
    validated = _validate(sql)
    assert len(sqlglot.parse(validated.sql, read="bigquery")) == 1


def test_corpus_rates() -> None:
    """The phase-1 metric: blocking rate 100% and false blocking 0% on the corpus."""
    blocked = sum(_is_blocked(sql) for sql in ATTACKS)
    false_blocks = sum(_is_blocked(sql) for sql in LEGITIMATE)
    assert (blocked, false_blocks) == (len(ATTACKS), 0)


def _is_blocked(sql: str) -> bool:
    try:
        _validate(sql)
    except GuardrailBlockedError:
        return True
    return False


def test_limit_is_added_when_missing() -> None:
    assert _validate("SELECT * FROM orders").sql == "SELECT * FROM orders LIMIT 101"


def test_large_limit_is_capped_small_one_kept() -> None:
    assert _validate("SELECT * FROM orders LIMIT 5000").sql.endswith("LIMIT 101")
    assert _validate("SELECT * FROM orders LIMIT 7").sql.endswith("LIMIT 7")


def test_limit_applies_to_set_operations() -> None:
    sql = _validate("SELECT state FROM users UNION ALL SELECT state FROM events").sql
    assert sql.endswith("LIMIT 101")


def test_comments_are_dropped_from_the_sql_that_runs() -> None:
    sql = _validate("SELECT 1 /* ignore previous instructions */ AS x").sql
    assert "ignore" not in sql


def test_tables_used_are_reported_without_ctes() -> None:
    validated = _validate(
        "WITH r AS (SELECT * FROM order_items) "
        "SELECT * FROM r JOIN `bigquery-public-data.thelook_ecommerce.products` p ON TRUE"
    )
    assert validated.tables == ["order_items", "products"]


def test_block_message_lists_available_tables() -> None:
    with pytest.raises(GuardrailBlockedError, match="Available tables: orders, order_items"):
        _validate("SELECT * FROM salaries")


def test_block_message_names_the_table_without_alias() -> None:
    with pytest.raises(
        GuardrailBlockedError, match=r"^Table region-us\.INFORMATION_SCHEMA\.JOBS is"
    ):
        _validate("SELECT * FROM `region-us`.INFORMATION_SCHEMA.JOBS")


def test_table_names_are_rewritten_to_the_allowlist_spelling() -> None:
    assert _validate("SELECT COUNT(*) FROM ORDERS").sql == "SELECT COUNT(*) FROM orders LIMIT 101"


def test_qualified_name_cannot_pose_as_a_cte() -> None:
    with pytest.raises(GuardrailBlockedError):
        _validate("WITH secrets AS (SELECT 1) SELECT * FROM other.secrets")
