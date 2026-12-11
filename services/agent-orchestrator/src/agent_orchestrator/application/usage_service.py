"""LLM usage service — persistence flush, summaries, and budget alerts.

This is roadmap steps 6 (persist the ledger) and 7 (budget alerts) as one
service, because the alert is a read over the same persisted rows the flush
writes — there is no alert without the ledger, and no second service to keep
in sync.

* ``flush`` drains a request-scoped in-memory :class:`UsageLedger` into
  ``agent.llm_usage``. Best-effort by design: usage accounting must never
  fail a chat turn or an agent run, so a flush failure is logged and
  swallowed here (the in-memory ledger still held the records for the
  request; they are lost with the process, which is the documented cost of
  best-effort accounting, not a silent data-corruption mode).
* ``summarize`` reads the persisted rows back through the repository and
  returns the ledger's own per-model aggregates (calls, tokens, mean/p95
  latency, cost — ``None`` cost where unpriced).
* ``budget_alert`` compares a day's persisted usage against caller-supplied
  thresholds (daily spend in USD, p95 latency in ms). Alerting only — it
  never blocks a call. A wrong threshold therefore cannot take the product
  down; it can only surface a number a human then judges.

Prices are caller-supplied config, never hardcoded provider prices — the
service receives ``prices_per_million`` from the caller (gateway config in
production, an explicit argument in tests) and passes it straight through.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog

from agent_orchestrator.domain.ports import UsageLedgerRepository
from agent_orchestrator.domain.usage import ModelUsageSummary, UsageLedger
from agent_orchestrator.shared.llm_metrics import record_llm_call, record_llm_spend

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class BudgetAlert:
    """One day's usage against the thresholds the caller configured."""

    engagement_id: str
    window_start: datetime
    window_end: datetime
    calls: int
    total_tokens: int
    total_cost_usd: float | None
    p95_latency_ms: float | None
    daily_budget_usd: float | None
    max_p95_latency_ms: float | None
    budget_exceeded: bool
    latency_exceeded: bool

    @property
    def any_exceeded(self) -> bool:
        return self.budget_exceeded or self.latency_exceeded


class UsageService:
    """Flush + summarize + alert over the persisted usage ledger."""

    def __init__(self, repository: UsageLedgerRepository) -> None:
        self._repository = repository

    async def flush(
        self,
        ledger: UsageLedger,
        *,
        engagement_id: str,
        user_id: str,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> int:
        """Persists every record in ``ledger``. Best-effort: on any failure
        logs and returns 0 rather than raising — see the module docstring."""
        records = list(ledger.records)
        if not records:
            return 0
        try:
            written = await self._repository.record_many(
                records,
                engagement_id=engagement_id,
                user_id=user_id,
                prices_per_million=prices_per_million,
            )
            # The flush is the one recording point that knows everything the metrics need:
            # the engagement, the per-call latency, which alias actually answered and whether
            # it was a fallback. Calls/latency are recorded per record; spend once per model
            # from the ledger's own totals (a model whose price is unknown records no spend —
            # unknown, never zero).
            for record in records:
                record_llm_call(
                    model_alias=record.model_alias,
                    engagement_id=engagement_id,
                    latency_ms=record.latency_ms,
                    fallback_used=record.fallback_used,
                )
            summaries = ledger.totals_per_model(prices_per_million)
            for summary in summaries.values():
                if summary.cost_usd is not None:
                    record_llm_spend(
                        model_alias=summary.model_alias,
                        engagement_id=engagement_id,
                        cost_usd=summary.cost_usd,
                    )
            return written
        except Exception as exc:  # noqa: BLE001 — usage accounting must not break chat/runs
            logger.warning(
                "usage_flush_failed",
                engagement_id=engagement_id,
                error=str(exc),
                dropped_records=len(records),
            )
            return 0

    async def spend_in_window(
        self,
        engagement_id: str,
        *,
        since: datetime,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> float | None:
        """Total priced spend in the window, or ``None`` when any recorded model is unpriced
        (unknown, never zero — a budget guard must treat ``None`` as "cannot prove under
        budget", not "free")."""
        ledger = await self._repository.load_ledger(engagement_id, since=since)
        return ledger.total_cost_usd(prices_per_million)

    async def summarize(
        self,
        engagement_id: str,
        *,
        since: datetime | None = None,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> dict[str, ModelUsageSummary]:
        """Per-model aggregates for the engagement (optionally since ``since``)."""
        ledger = await self._repository.load_ledger(engagement_id, since=since)
        return ledger.totals_per_model(prices_per_million)

    async def budget_alert(
        self,
        engagement_id: str,
        *,
        daily_budget_usd: float | None = None,
        max_p95_latency_ms: float | None = None,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
        now: datetime | None = None,
    ) -> BudgetAlert:
        """One day's usage (trailing 24h) against the supplied thresholds.

        ``total_cost_usd`` is ``None`` when any recorded model is unpriced —
        the ledger refuses a partial total, and so does this alert: a
        ``budget_exceeded=False`` on a ``None`` cost means "unknown", not
        "under budget", and the caller must read the ``None``.
        """
        end = now or datetime.now(UTC)
        start = end - timedelta(hours=24)
        ledger = await self._repository.load_ledger(engagement_id, since=start)
        total_cost = ledger.total_cost_usd(prices_per_million)
        budget_exceeded = (
            daily_budget_usd is not None
            and total_cost is not None
            and total_cost > daily_budget_usd
        )
        p95 = ledger.p95_latency_ms
        latency_exceeded = (
            max_p95_latency_ms is not None and p95 is not None and p95 > max_p95_latency_ms
        )
        return BudgetAlert(
            engagement_id=engagement_id,
            window_start=start,
            window_end=end,
            calls=ledger.call_count,
            total_tokens=ledger.total_tokens,
            total_cost_usd=total_cost,
            p95_latency_ms=p95,
            daily_budget_usd=daily_budget_usd,
            max_p95_latency_ms=max_p95_latency_ms,
            budget_exceeded=budget_exceeded,
            latency_exceeded=latency_exceeded,
        )
