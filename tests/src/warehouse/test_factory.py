from src.config import Settings
from src.costs import CostTracker
from src.warehouse import make_warehouse
from src.warehouse.duckdb import DuckDBWarehouse


def test_duckdb_is_the_default_and_needs_no_credentials(settings: Settings) -> None:
    local = settings.model_copy(
        update={"warehouse": "duckdb", "gcp_project_id": None, "gcp_sa_key_json": None}
    )
    assert isinstance(make_warehouse(local, CostTracker("test", local)), DuckDBWarehouse)
