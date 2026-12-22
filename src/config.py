"""Project settings, read from environment variables (pydantic-settings).

Secrets come only from env vars (Codespaces secrets). Never ANTHROPIC_API_KEY:
the project key lives in SQL_AGENT_ANTHROPIC_API_KEY. The GCP service account arrives as a
JSON string in GCP_SA_KEY_JSON and is never written to disk.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

GB = 1_000_000_000  # BigQuery bills in decimal units


class ModelPrice(BaseModel):
    """USD per million tokens. Long-context rates apply when the prompt exceeds the threshold."""

    input_per_mtok: float
    output_per_mtok: float
    long_context_threshold: int | None = None
    long_input_per_mtok: float | None = None
    long_output_per_mtok: float | None = None
    cache_write_multiplier: float = 1.25
    cache_read_multiplier: float = 0.1


def _default_model_prices() -> dict[str, ModelPrice]:
    # Anthropic first-party prices (platform.claude.com/docs/en/models/haiku-5-5/overview,
    # checked 2026-12-18). Only Haiku: a larger model needs the user's approval.
    return {
        "claude-haiku-5-5": ModelPrice(
            input_per_mtok=0.10,
            output_per_mtok=0.50,
            long_context_threshold=100_000,
            long_input_per_mtok=0.50,
            long_output_per_mtok=2.50,
        ),
    }


def _default_table_allowlist() -> tuple[str, ...]:
    return (
        "orders",
        "order_items",
        "products",
        "users",
        "events",
        "inventory_items",
        "distribution_centers",
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # Secrets
    sql_agent_anthropic_api_key: SecretStr | None = None
    gcp_project_id: str | None = None
    gcp_sa_key_json: SecretStr | None = None

    # Models
    agent_model: str = "claude-haiku-5-5"
    agent_effort: str = "low"
    agent_max_tokens: int = 2000
    model_prices: dict[str, ModelPrice] = Field(default_factory=_default_model_prices)

    # Agent loop
    max_agent_steps: int = 6
    max_sql_retries: int = 2
    max_question_chars: int = 2000
    # Rows of a query result shown to the LLM (the API still returns up to max_rows).
    agent_result_rows: int = 20
    # MCP server the agent talks to: a streamable HTTP URL (phase 5) or, when unset, the
    # server built in-process (same tools and guardrails, MCP protocol in memory).
    mcp_url: str | None = None

    # API
    port: int = 8003
    # Where the Streamlit UI finds the API (in compose: http://sql-agent-api:8003).
    api_url: str = "http://localhost:8003"
    api_timeout_s: float = 120.0

    # LLM response cache (key = hash of model + request): rerunning a question is free.
    llm_cache_enabled: bool = True
    llm_cache_dir: Path = Path("data/llm_cache")

    # Warehouse
    warehouse: Literal["duckdb", "bigquery"] = "duckdb"
    bigquery_dataset: str = "bigquery-public-data.thelook_ecommerce"
    bigquery_location: str = "US"  # where the public dataset lives; jobs must run there
    table_allowlist: tuple[str, ...] = Field(default_factory=_default_table_allowlist)
    sample_dir: Path = Path("data/sample")
    # scripts/export_sample.py keeps users with MOD(id, n) = 0 and their orders, items and
    # events: a consistent slice of the dataset, small enough to commit.
    sample_user_modulus: int = 50
    export_timeout_s: float = 300.0
    max_rows: int = 100
    max_sql_chars: int = 20_000  # longer SQL is refused before parsing
    query_timeout_s: float = 30.0
    describe_sample_rows: int = 3
    max_bytes_per_query: int = 1 * GB
    max_bytes_per_month: int = 100 * GB  # well below the Sandbox's 1 TB

    # Business glossary served by the get_business_glossary tool.
    glossary_path: Path = Path("glossary/glossary.yaml")

    # Evals (evals/run.py)
    eval_golden_path: Path = Path("evals/golden.jsonl")
    eval_adversarial_path: Path = Path("evals/adversarial.jsonl")
    eval_legitimate_path: Path = Path("evals/legitimate.jsonl")
    eval_paraphrases_path: Path = Path("evals/paraphrases.jsonl")
    eval_results_dir: Path = Path("evals/results")

    # Tracing (OpenTelemetry): services continue the caller's trace from the W3C
    # `traceparent` header (HTTP) or `_meta.traceparent` (MCP stdio). Spans are exported over
    # OTLP/HTTP only when an endpoint is set (e.g. Langfuse); unset, nothing leaves.
    otel_service_name: str = "mcp-sql-agent"
    otel_exporter_otlp_traces_endpoint: str | None = None
    # "key=value,key2=value2" (Langfuse: "Authorization=Basic <base64 public:secret>").
    otel_exporter_otlp_traces_headers: SecretStr | None = None
    # Not traced: the healthcheck runs every few seconds and would bury the real traces.
    otel_excluded_urls: str = "health"

    # Cost control
    # The API credit (US$ 5.00) is shared by three projects; this is this repo's share.
    # Counts only this repo's ledger, so it does not protect the whole account.
    budget_total_usd: float = 1.50
    budget_per_run_usd: float = 0.30
    cost_ledger_path: Path = Path("data/cost_ledger.jsonl")
    chars_per_token_estimate: float = 3.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
