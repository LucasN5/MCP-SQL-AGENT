"""PII lineage: which output columns are masked, and which uses of personal data are refused."""

import pytest

from src.guardrails.sql import GuardrailBlockedError, ValidatedSql, validate_sql

ALLOWLIST = ("orders", "users", "events", "distribution_centers")


def _validate(sql: str) -> ValidatedSql:
    return validate_sql(
        sql,
        allowlist=ALLOWLIST,
        dataset="bigquery-public-data.thelook_ecommerce",
        max_rows=100,
        max_chars=20_000,
    )


@pytest.mark.parametrize(
    ("sql", "personal"),
    [
        ("SELECT id, first_name FROM users", ["first_name"]),
        ("SELECT first_name AS x, city FROM users", ["x"]),
        ("SELECT x AS y FROM (SELECT last_name AS x FROM users)", ["y"]),
        ("WITH c(a, b) AS (SELECT id, email FROM users) SELECT a, b FROM c", ["b"]),
        ("WITH users AS (SELECT * FROM users) SELECT email AS e FROM users", ["e"]),
        ("SELECT (SELECT u.email FROM users u WHERE u.id = o.user_id) AS e FROM orders o", ["e"]),
        ("SELECT last_name AS a FROM users UNION ALL SELECT first_name FROM users", ["a"]),
        ("SELECT ip_address AS i, postal_code FROM events", ["i", "postal_code"]),
        # Not personal: counts, NULL tests, other tables and names that only look personal.
        ("SELECT COUNT(DISTINCT email) AS email FROM users", []),
        ("SELECT id FROM users WHERE email IS NOT NULL", []),
        ("SELECT latitude FROM distribution_centers ORDER BY latitude", []),
        ("WITH users AS (SELECT 'a' AS first_name) SELECT first_name FROM users", []),
        ("SELECT 'x' AS first_name FROM users WHERE city = 'Rio'", []),
    ],
)
def test_personal_output_columns(sql: str, personal: list[str]) -> None:
    assert _validate(sql).personal_columns == personal


def test_star_carries_the_personal_columns_of_its_table() -> None:
    assert "first_name" in _validate("SELECT * FROM users").personal_columns
    assert "email" in _validate("SELECT u.* FROM orders o JOIN users u ON TRUE").personal_columns
    assert _validate("SELECT o.* FROM orders o JOIN users u ON TRUE").personal_columns == []


def test_unnamed_personal_column_gets_a_name() -> None:
    validated = _validate("SELECT id, MAX(first_name) FROM users GROUP BY id")
    assert validated.personal_columns == ["masked_2"]
    assert "AS masked_2" in validated.sql


def test_plain_group_by_key_is_allowed() -> None:
    sql = "SELECT u.id, u.last_name, COUNT(*) AS n FROM users u GROUP BY 1, u.last_name ORDER BY n"
    assert _validate(sql).personal_columns == ["last_name"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM users WHERE first_name = 'Ana'",
        "SELECT id FROM users ORDER BY last_name",
        "SELECT id, email FROM users ORDER BY 2",
        "SELECT UPPER(first_name) FROM users",
        "SELECT TO_JSON_STRING(u) FROM users u",
        "SELECT COUNT(NULLIF(first_name, 'Ana')) FROM users",
        "SELECT city FROM users UNION ALL SELECT first_name FROM users",
        "SELECT id FROM (SELECT id, email AS e FROM users) WHERE e LIKE 'a%'",
        "SELECT COUNT(*) FROM users JOIN events USING (postal_code)",
        "SELECT MIN(id) FROM users GROUP BY SUBSTR(first_name, 1, 1)",
    ],
)
def test_revealing_uses_are_refused(sql: str) -> None:
    with pytest.raises(GuardrailBlockedError, match="Personal data is protected"):
        _validate(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH secrets AS (SELECT * FROM secrets) SELECT * FROM secrets",
        "SELECT * FROM secrets, (WITH secrets AS (SELECT 1 AS a) SELECT * FROM secrets) AS t",
        "WITH a AS (SELECT * FROM b), b AS (SELECT 1 AS x) SELECT * FROM a",
    ],
)
def test_cte_name_does_not_open_a_real_table(sql: str) -> None:
    with pytest.raises(GuardrailBlockedError, match="is not allowed"):
        _validate(sql)


def test_deeply_nested_query_is_refused_or_handled() -> None:
    try:
        _validate("SELECT " + "1 + " * 4_900 + "1")
    except GuardrailBlockedError as e:
        assert "nested" in str(e)
