"""OpenTelemetry setup for the Agent Orchestration service.

Mirror of ``apps/api``'s ``shared/telemetry.py`` — same Collector, same
two-entry-point split, same reasoning (see that module's docstring for why
``instrument_app`` must run immediately after constructing the ``FastAPI()``
instance while ``configure_providers`` is deferred to lifespan startup).

The one difference is the service name (``agent-orchestrator``), so a trace
that starts in the API and continues here — a Ray action calling back
into ``apps/api``, or an investigation run's tool calls — is joinable across
both services in the Collector. Manual spans are reserved for LangGraph node
boundaries (``application/nodes.py``); auto-instrumentation covers the
generic request/DB-call layer.
"""

from __future__ import annotations

from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from agent_orchestrator.shared.settings import Settings

_SERVICE_NAME = "agent-orchestrator"

# Bounds the per-RPC export timeout to the Collector — deliberately short, the
# same 1s ``apps/api`` verified empirically (a `shutdown()` with no Collector
# reachable took ~7.4s on the SDK default, 0.014s after this was set).
_EXPORT_TIMEOUT_SECONDS = 1


def instrument_app(app: FastAPI) -> None:
    """Installs OTel's ASGI middleware on this specific app instance. Call
    immediately after constructing ``FastAPI(...)``, before registering any
    ``@app.middleware`` — see this module's docstring and ``apps/api``'s
    ``shared/telemetry.py`` for why the ordering is load-bearing."""
    FastAPIInstrumentor.instrument_app(app)


def configure_providers(settings: Settings) -> tuple[TracerProvider, MeterProvider]:
    """Constructs the real ``TracerProvider``/``MeterProvider`` (each with a
    live background export thread) and sets them as OTel's process-wide
    active providers. Call from the FastAPI lifespan's startup, not at
    import/construction time — see ``apps/api``'s ``shared/telemetry.py``
    for why deferring matters (a live background thread per module import
    that never runs).

    Safe to call when the Collector isn't reachable — the OTLP exporters
    retry/batch in the background and never block the request path.
    Returns both providers so the caller can shut them down gracefully.
    """
    resource = Resource.create(
        {SERVICE_NAME: _SERVICE_NAME, "deployment.environment": settings.environment}
    )

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=settings.otel_exporter_endpoint,
                insecure=True,
                timeout=_EXPORT_TIMEOUT_SECONDS,
            ),
            export_timeout_millis=_EXPORT_TIMEOUT_SECONDS * 1000,
        )
    )
    trace.set_tracer_provider(tracer_provider)

    metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(
            endpoint=settings.otel_exporter_endpoint,
            insecure=True,
            timeout=_EXPORT_TIMEOUT_SECONDS,
        ),
    )
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
    metrics.set_meter_provider(meter_provider)

    # Some releases of these instrumentors ship untyped constructors (upstream gap); the ignore is
    # tolerant so it is a no-op on versions that are typed.
    SQLAlchemyInstrumentor().instrument()  # type: ignore[no-untyped-call,unused-ignore]
    HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call,unused-ignore]

    return tracer_provider, meter_provider


def shutdown_telemetry(tracer_provider: TracerProvider, meter_provider: MeterProvider) -> None:
    """Flushes any queued spans/metrics before process exit — bounded to
    ``_EXPORT_TIMEOUT_SECONDS``, not an unbounded wait."""
    tracer_provider.shutdown()
    meter_provider.shutdown()


def current_trace_id() -> str | None:
    """The active span's trace id as a hex string, or ``None`` if no span is
    active — what ``main.py``'s request middleware binds into every structlog
    line so a log line and its OTel trace are always joinable."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None
    return format(span_context.trace_id, "032x")
