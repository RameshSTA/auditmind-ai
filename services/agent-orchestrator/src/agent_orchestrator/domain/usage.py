"""LLM usage value objects — pure accounting over completed model calls.

Records one row per LLM call (model alias, token counts, wall-clock latency) and
aggregates them per model: call count, total tokens, mean/p95 latency, and cost —
but cost is computed **only** from prices the caller supplies. No provider price
is baked in here: published per-token prices change, differ by region and tier,
and an invented price would silently turn the ledger into a fiction. When no price
is supplied for a model, that model's cost is ``None`` (unknown), never zero —
zero would claim the call was free.

Token counts come from :class:`ModelResponse` (``input_tokens`` /
``output_tokens``), which the LiteLLM gateway adapter fills from the provider
response; a fake client reports 0, so usage recorded in tests is structurally
correct but numerically empty — the ledger measures, it does not invent usage.

This lives in ``domain/`` (not ``application/``) so the ``UsageLedgerRepository``
port in ``domain/ports.py`` can name these types without an application-layer
import: the ledger is pure value-object accounting with no service dependencies.
``application/llm_usage.py`` re-exports everything here so existing imports
keep working. What this deliberately does *not* do: it does not call any model,
does not persist anything (persistence is ``infrastructure/usage_repository.py``
+ ``application/usage_service.py``), and it does not enforce a budget or rate
limit — it is the measurement a budget would be built on, not the budget itself.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class LlmUsageRecord:
    """One completed LLM call, as the ledger records it.

    ``model_alias`` is the LiteLLM alias (``audit-primary`` / ``audit-cheap``), not a
    raw provider model id — the same alias every caller already passes to
    :meth:`LlmClient.complete`. ``latency_ms`` is caller-measured wall-clock time
    for the call. ``timestamp`` defaults to the moment the record is built when
    the caller does not supply one.
    """

    model_alias: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    timestamp: datetime | None = None
    # Whether the Router's fallback chain served this call. ``model_alias`` is the alias
    # that actually answered; ``fallback_model`` is the alias that was asked for (``None``
    # when no fallback happened) — so the ledger shows "asked X, served Y". Recorded from
    # the gateway response, never inferred afterwards.
    fallback_used: bool = False
    fallback_model: str | None = None

    def __post_init__(self) -> None:
        if not self.model_alias.strip():
            raise ValueError("model_alias must not be blank")
        if self.prompt_tokens < 0:
            raise ValueError("prompt_tokens must not be negative")
        if self.completion_tokens < 0:
            raise ValueError("completion_tokens must not be negative")
        if self.latency_ms < 0 or not math.isfinite(self.latency_ms):
            raise ValueError("latency_ms must be a finite, non-negative number")

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def cost_usd(
        self,
        *,
        prompt_price_per_million: float | None,
        completion_price_per_million: float | None,
    ) -> float | None:
        """Cost of this call in USD, or ``None`` when either price is not supplied.

        Prices are per 1M tokens, caller-supplied (e.g. from the gateway config or
        a pricing table the operator maintains). A missing price means "unknown",
        not "free" — hence ``None`` rather than 0.0.
        """
        if prompt_price_per_million is None or completion_price_per_million is None:
            return None
        if prompt_price_per_million < 0 or completion_price_per_million < 0:
            raise ValueError("per-1M-token prices must not be negative")
        return (
            self.prompt_tokens * prompt_price_per_million / 1_000_000
            + self.completion_tokens * completion_price_per_million / 1_000_000
        )


@dataclass(frozen=True)
class ModelUsageSummary:
    """Aggregate usage for one model alias."""

    model_alias: str
    calls: int
    prompt_tokens: int
    completion_tokens: int
    mean_latency_ms: float | None
    p95_latency_ms: float | None
    cost_usd: float | None
    # How many of the calls were served by a fallback (the alias asked for was not the
    # alias that answered) — the degraded-mode count the UI shows next to the model.
    fallback_calls: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _p95(values: list[float]) -> float | None:
    """Nearest-rank 95th percentile; ``None`` when there are no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(0.95 * len(ordered))
    return ordered[max(0, rank - 1)]


class UsageLedger:
    """In-memory aggregate of LLM usage records.

    Append-only: ``record()`` adds one call, everything else is a read over the
    recorded calls. ``total_cost_usd`` returns ``None`` unless *every* recorded
    model has a supplied price — a partial total would silently understate spend,
    so the ledger refuses to produce one and the caller must supply the missing
    price (or accept the per-model ``cost_usd`` values, which are ``None`` for
    unpriced models individually).
    """

    def __init__(self) -> None:
        self._records: list[LlmUsageRecord] = []

    def record(self, record: LlmUsageRecord) -> None:
        self._records.append(record)

    @property
    def records(self) -> tuple[LlmUsageRecord, ...]:
        return tuple(self._records)

    @property
    def call_count(self) -> int:
        return len(self._records)

    @property
    def total_tokens(self) -> int:
        return sum(r.total_tokens for r in self._records)

    @property
    def mean_latency_ms(self) -> float | None:
        return _mean([r.latency_ms for r in self._records])

    @property
    def p95_latency_ms(self) -> float | None:
        return _p95([r.latency_ms for r in self._records])

    def totals_per_model(
        self,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> dict[str, ModelUsageSummary]:
        """Per-model aggregates. ``prices_per_million`` maps a model alias to
        ``(prompt_price_per_million, completion_price_per_million)``; a model
        absent from it gets ``cost_usd=None``."""
        prices = prices_per_million or {}
        by_model: dict[str, list[LlmUsageRecord]] = {}
        for record in self._records:
            by_model.setdefault(record.model_alias, []).append(record)
        summaries: dict[str, ModelUsageSummary] = {}
        for model_alias, records in by_model.items():
            latencies = [r.latency_ms for r in records]
            price = prices.get(model_alias)
            cost: float | None = None
            if price is not None:
                costs = [
                    r.cost_usd(
                        prompt_price_per_million=price[0],
                        completion_price_per_million=price[1],
                    )
                    for r in records
                ]
                cost = sum(c for c in costs if c is not None)
            summaries[model_alias] = ModelUsageSummary(
                model_alias=model_alias,
                calls=len(records),
                prompt_tokens=sum(r.prompt_tokens for r in records),
                completion_tokens=sum(r.completion_tokens for r in records),
                mean_latency_ms=_mean(latencies),
                p95_latency_ms=_p95(latencies),
                cost_usd=cost,
                fallback_calls=sum(1 for r in records if r.fallback_used),
            )
        return summaries

    def total_cost_usd(
        self,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> float | None:
        """Total cost across all recorded calls, or ``None`` when any recorded
        model has no supplied price (see the class docstring)."""
        if not self._records:
            return 0.0
        prices = prices_per_million or {}
        total = 0.0
        for record in self._records:
            price = prices.get(record.model_alias)
            if price is None:
                return None
            cost = record.cost_usd(
                prompt_price_per_million=price[0],
                completion_price_per_million=price[1],
            )
            if cost is None:  # unreachable given the check above; kept for safety
                return None
            total += cost
        return total
