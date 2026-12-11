"""The hard budget cap — the Wave 1 cost story's enforcement point.

A per-engagement daily budget that **halts requests when exceeded**, not a soft alert:
``check()`` raises :class:`BudgetExceededError` before the next model call is made, and the
caller does not retry around it. Spend is read from the persisted ledger (trailing 24h, via
``UsageService.spend_in_window``), so the cap survives restarts and covers every caller
that flushed usage — graph runs, Ray turns and standing evals.

Two honesty rules:

* **Unknown cost never reads as under budget.** If any recorded model is unpriced the
  ledger refuses a partial total (``None``); the guard then raises on the next call
  *unless* the caller explicitly allows unknown cost (``allow_unpriced``) — in production
  the lined-up aliases are all priced in the gateway config, so ``None`` means a config
  mistake, and failing closed is the safe side.
* **A cached check is a floor, not a snapshot.** Spend only grows within a window, so a
  check within ``min_check_interval_seconds`` of the last one re-uses the last computed
  total: if it was already over budget the call is refused immediately; if it was under,
  the next call may spend up to the interval's worth of extra cost before the next DB
  read — a bounded overrun (15s of calls), documented here rather than hidden.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.shared.errors import BudgetExceededError


class BudgetGuard:
    """Enforces a hard per-engagement daily spend cap before model calls."""

    def __init__(
        self,
        usage_service: UsageService,
        *,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
        min_check_interval_seconds: float = 15.0,
    ) -> None:
        self._usage_service = usage_service
        self._prices_per_million = prices_per_million
        self._min_check_interval_seconds = min_check_interval_seconds
        # engagement_id -> (checked_at_monotonic, last_total_cost_usd | None)
        self._last_checks: dict[str, tuple[float, float | None]] = {}

    async def check(
        self,
        engagement_id: str,
        *,
        daily_budget_usd: float,
        allow_unpriced: bool = False,
        now: datetime | None = None,
    ) -> None:
        """Raises :class:`BudgetExceededError` when the trailing-24h spend for the
        engagement is over ``daily_budget_usd`` (or cannot be priced and ``allow_unpriced``
        is False). Does nothing when under budget."""
        end = now or datetime.now(UTC)
        checked_at = time.monotonic()
        cached = self._last_checks.get(engagement_id)
        if cached is not None and checked_at - cached[0] < self._min_check_interval_seconds:
            total_cost = cached[1]
        else:
            total_cost = await self._usage_service.spend_in_window(
                engagement_id,
                since=end - timedelta(hours=24),
                prices_per_million=self._prices_per_million,
            )
            self._last_checks[engagement_id] = (checked_at, total_cost)
        if total_cost is None:
            if not allow_unpriced:
                raise BudgetExceededError(
                    "LLM spend for this engagement cannot be priced (an unpriced "
                    "model was used); refusing the call rather than spending "
                    "against an unknown budget. Add the model to the gateway "
                    "config pricing section."
                )
            return
        if total_cost > daily_budget_usd:
            raise BudgetExceededError(
                f"Daily LLM budget exceeded for engagement {engagement_id}: "
                f"spent ${total_cost:.2f} of ${daily_budget_usd:.2f} in the last 24h."
            )
