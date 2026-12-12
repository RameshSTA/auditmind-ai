"""Postgres adapter for the persisted LLM usage ledger (``agent.llm_usage``).

Writes through SQLAlchemy the same way this service's other owned-table
repositories do. Every method operates within the request's own RLS-bound
session (``app.current_user_id`` set by ``set_rls_user_context``), so none of
these queries adds a ``WHERE engagement_id`` clause of its own for isolation:
the RLS policy on ``agent.llm_usage`` enforces it, exactly as it does for
every engagement-scoped table in this service.

Aggregation (per-model totals, p95 latency) is computed in Python over the
rows the database returns, reusing ``application/llm_usage.py``'s own
``UsageLedger`` — one aggregation implementation, not a second SQL dialect
of the same math. The row volume is bounded by the retention the caller
applies (see ``UsageService``), and the query is indexed on
``(engagement_id, created_at)``; if usage ever grows past the point where
in-Python aggregation is sensible, the SQL moves here and the ledger stays
the unit-tested definition of the math.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_orchestrator.domain.usage import LlmUsageRecord, UsageLedger
from agent_orchestrator.infrastructure.models import LlmUsageModel


class PostgresUsageLedgerRepository:
    """``agent.llm_usage`` persistence for the usage ledger."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_many(
        self,
        records: list[LlmUsageRecord],
        *,
        engagement_id: str,
        user_id: str,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> int:
        """Persists ``records`` as ``agent.llm_usage`` rows. Returns the row count.

        Cost is computed per record from the caller-supplied prices (see
        ``LlmUsageRecord.cost_usd``); a model with no supplied price stores
        ``cost_usd=NULL`` (unpriced, never zero). No-op for an empty list.
        """
        prices = prices_per_million or {}
        for record in records:
            price = prices.get(record.model_alias)
            cost: float | None = None
            if price is not None:
                cost = record.cost_usd(
                    prompt_price_per_million=price[0],
                    completion_price_per_million=price[1],
                )
            # Only pass created_at when the record carries a timestamp: an
            # explicit None would insert NULL into a NOT NULL column instead
            # of letting the server default (now()) apply.
            model_kwargs: dict[str, object] = {
                "engagement_id": engagement_id,
                "user_id": user_id,
                "model_alias": record.model_alias,
                "prompt_tokens": record.prompt_tokens,
                "completion_tokens": record.completion_tokens,
                "latency_ms": record.latency_ms,
                "cost_usd": cost,
                "fallback_used": record.fallback_used,
                "fallback_model": record.fallback_model,
            }
            if record.timestamp is not None:
                model_kwargs["created_at"] = record.timestamp
            self._session.add(LlmUsageModel(**model_kwargs))
        return len(records)

    async def load_ledger(
        self, engagement_id: str, *, since: datetime | None = None
    ) -> UsageLedger:
        """Loads the engagement's usage rows (optionally since ``since``) into
        an in-memory :class:`UsageLedger`, so the endpoint's per-model totals
        and p95 latencies are the ledger's own math, not a re-implementation."""
        stmt = select(LlmUsageModel).where(LlmUsageModel.engagement_id == engagement_id)
        if since is not None:
            stmt = stmt.where(LlmUsageModel.created_at >= since)
        stmt = stmt.order_by(LlmUsageModel.created_at)
        rows = (await self._session.execute(stmt)).scalars().all()
        ledger = UsageLedger()
        for row in rows:
            ledger.record(
                LlmUsageRecord(
                    model_alias=row.model_alias,
                    prompt_tokens=row.prompt_tokens,
                    completion_tokens=row.completion_tokens,
                    latency_ms=row.latency_ms,
                    timestamp=row.created_at,
                    fallback_used=bool(row.fallback_used),
                    fallback_model=row.fallback_model,
                )
            )
        return ledger
