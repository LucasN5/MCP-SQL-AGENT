from src.guardrails.pii import MASK, mask_records, mask_rows, pii_columns
from src.warehouse.base import JsonScalar


def test_pii_columns_depend_on_the_tables_read() -> None:
    assert "email" in pii_columns(["orders", "users"])
    assert "ip_address" in pii_columns(["events"])
    assert pii_columns(["orders", "distribution_centers"]) == frozenset()


def test_columns_of_users_are_masked_by_type() -> None:
    rows = mask_rows(
        ["id", "first_name", "latitude", "city"],
        [[1, "Ana", -23.5, "São Paulo"], [2, None, None, "Rio"]],
        ["first_name", "latitude"],
    )
    assert rows == [[1, MASK, None, "São Paulo"], [2, None, None, "Rio"]]


def test_column_match_ignores_case() -> None:
    assert mask_rows(["EMAIL"], [["x"]], ["email"]) == [[MASK]]


def test_repeated_columns_are_masked() -> None:
    assert mask_rows(["first_name_1", "city_1"], [["Ana", "Rio"]], ["first_name"]) == [
        [MASK, "Rio"]
    ]


def test_other_columns_are_kept() -> None:
    assert mask_rows(["latitude"], [[40.7]], []) == [[40.7]]


def test_emails_are_masked_in_any_column() -> None:
    rows = mask_rows(["contact"], [["write to ana.silva+x@example.com.br now"]], [])
    assert rows == [[f"write to {MASK} now"]]


def test_mask_records() -> None:
    records: list[dict[str, JsonScalar]] = [{"id": 1, "email": "a@b.com", "age": 30}]
    assert mask_records(records, ["users"]) == [{"id": 1, "email": MASK, "age": 30}]
    assert mask_records([], ["users"]) == []
