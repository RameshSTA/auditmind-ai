"""OpenTelemetry instruments for LLM spend and latency — the Prometheus-style metrics the
Wave 1 cost story needs, over the OTel pipeline this service already runs (``shared/
telemetry.py`` configures the MeterProvider; these instruments are no-ops until it does).

Three instruments, all labelled per model / engagement so cost and latency are attributable,
not global:

* ``auditmind.llm.calls`` — counter of completed model calls (``model_alias`` = the alias
  that actually answered, ``engagement_id``, ``fallback_used``).
* ``auditmind.llm.latency_ms`` — histogram of per-call wall-clock latency.
* ``auditmind.llm.spend_usd`` — counter of priced spend (``model_alias``, ``engagement_id``);
  recorded at flush time, when prices are known — a call whose model is unpriced records no
  spend (unknown, never zero).

Instruments are created lazily and cached on first use: importing this module (or calling
these functions before ``configure_providers`` runs, as unit tests do) must never raise and
never start an exporter — the OTel API returns no-op instruments until a provider is set.
"""

from __future__ import annotations

from opentelemetry import metrics

from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

_METER_NAME = "auditmind.agent-orchestrator"

_calls_counter = None
_latency_histogram = None
_spend_counter = None


def _instruments() -> tuple[object, object, object]:
    global _calls_counter, _latency_histogram, _spend_counter
    if _calls_counter is None:
        meter = metrics.get_meter(_METER_NAME)
        _calls_counter = meter.create_counter(
            "auditmind.llm.calls",
            description="Completed LLM calls, by serving model alias and engagement.",
        )
        _latency_histogram = meter.create_histogram(
            "auditmind.llm.latency_ms",
            description="Per-call LLM wall-clock latency in milliseconds.",
            unit="ms",
        )
        _spend_counter = meter.create_counter(
            "auditmind.llm.spend_usd",
            description="Priced LLM spend in USD, by serving model alias and engagement.",
            unit="USD",
        )
    return _calls_counter, _latency_histogram, _spend_counter


def record_llm_call(
    *,
    model_alias: str,
    engagement_id: str,
    latency_ms: float,
    fallback_used: bool,
) -> None:
    """Records one completed model call (counter + latency histogram). Never raises: metrics
    must not break the call they measure."""
    try:
        calls, latency, _ = _instruments()
        attributes = {
            "model_alias": model_alias,
            "engagement_id": engagement_id,
            "fallback_used": str(fallback_used).lower(),
        }
        calls.add(1, attributes)  # type: ignore[attr-defined]
        latency.record(latency_ms, attributes)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — metrics must never break the call
        logger.debug("llm_metrics_record_failed", exc_info=True)


def record_llm_spend(*, model_alias: str, engagement_id: str, cost_usd: float) -> None:
    """Records priced spend for one model over one flush (counter). ``cost_usd`` must be a
    real priced figure — unpriced calls record nothing here (unknown, never zero)."""
    try:
        _, _, spend = _instruments()
        spend.add(  # type: ignore[attr-defined]
            cost_usd,
            {"model_alias": model_alias, "engagement_id": engagement_id},
        )
    except Exception:  # noqa: BLE001 — metrics must never break the flush
        logger.debug("llm_spend_record_failed", exc_info=True)
