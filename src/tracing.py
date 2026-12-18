"""OpenTelemetry tracing for the API and the MCP server.

FastAPI is instrumented so each request continues the trace named in the W3C `traceparent`
header (a caller such as the multi-agent system sees this service inside its own trace) or
starts a new one. The MCP server installs the same provider and continues the trace from the
header (HTTP) or from `_meta.traceparent` (stdio). Each tool and each paid call add child
spans with `sql.*` attributes (src/costs.py).

Only the long-running services set a tracer provider. Scripts and evals keep
OpenTelemetry's no-op default, so their spans cost nothing and go nowhere. Without
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, nothing is exported even from the services.
"""

from __future__ import annotations

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from src.config import Settings


def parse_headers(raw: str) -> dict[str, str]:
    """ "k=v,k2=v2" (the OTEL_EXPORTER_OTLP_HEADERS format) -> dict. Values may contain "="."""
    headers: dict[str, str] = {}
    for item in raw.split(","):
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"invalid OTLP header {item!r}; expected key=value")
        headers[key.strip()] = value.strip()
    return headers


def make_tracer_provider(settings: Settings) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: settings.otel_service_name}))
    endpoint = settings.otel_exporter_otlp_traces_endpoint
    if endpoint:
        raw = settings.otel_exporter_otlp_traces_headers
        headers = parse_headers(raw.get_secret_value()) if raw else None
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, headers=headers))
        )
    return provider


def install_tracer_provider(settings: Settings) -> TracerProvider:
    """Install the global tracer provider once per process (API or MCP server)."""
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        return current
    provider = make_tracer_provider(settings)
    trace.set_tracer_provider(provider)
    return provider


def setup_tracing(app: FastAPI, settings: Settings) -> TracerProvider:
    """Install the global tracer provider and instrument the app."""
    provider = install_tracer_provider(settings)
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=settings.otel_excluded_urls,
        exclude_spans=["receive", "send"],  # one span per request, not per ASGI message
    )
    return provider
