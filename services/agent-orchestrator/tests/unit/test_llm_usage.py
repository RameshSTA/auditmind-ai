"""Unit tests for the LLM usage / cost-latency ledger
(``application/llm_usage.py``) — pure accounting, no model call, no prices invented."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent_orchestrator.application.llm_usage import LlmUsageRecord, UsageLedger


def _record(
    model: str = "primary-model",
    prompt_tokens: int = 100,
    completion_tokens: int = 50,
    latency_ms: float = 200.0,
) -> LlmUsageRecord:
    return LlmUsageRecord(
        model_alias=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        timestamp=datetime(2026, 11, 29, tzinfo=UTC),
    )


def test_record_total_tokens_is_prompt_plus_completion() -> None:
    assert _record(prompt_tokens=100, completion_tokens=50).total_tokens == 150


def test_cost_is_none_when_no_price_supplied() -> None:
    record = _record()

    assert record.cost_usd(prompt_price_per_million=None, completion_price_per_million=None) is None
    assert record.cost_usd(prompt_price_per_million=2.0, completion_price_per_million=None) is None


def test_cost_uses_caller_supplied_per_million_prices_only() -> None:
    record = _record(prompt_tokens=1_000_000, completion_tokens=500_000)

    cost = record.cost_usd(prompt_price_per_million=2.0, completion_price_per_million=8.0)

    assert cost == pytest.approx(2.0 + 4.0)


def test_negative_tokens_or_latency_raise() -> None:
    with pytest.raises(ValueError, match="prompt_tokens"):
        _record(prompt_tokens=-1)
    with pytest.raises(ValueError, match="completion_tokens"):
        _record(completion_tokens=-1)
    with pytest.raises(ValueError, match="latency_ms"):
        _record(latency_ms=-1.0)
    with pytest.raises(ValueError, match="model_alias"):
        _record(model="  ")


def test_empty_ledger_has_zero_calls_and_zero_cost() -> None:
    ledger = UsageLedger()

    assert ledger.call_count == 0
    assert ledger.total_tokens == 0
    assert ledger.mean_latency_ms is None
    assert ledger.p95_latency_ms is None
    assert ledger.total_cost_usd() == 0.0
    assert ledger.totals_per_model() == {}


def test_ledger_aggregates_per_model() -> None:
    ledger = UsageLedger()
    ledger.record(
        _record("primary-model", prompt_tokens=100, completion_tokens=50, latency_ms=200.0)
    )
    ledger.record(
        _record("primary-model", prompt_tokens=300, completion_tokens=150, latency_ms=400.0)
    )
    ledger.record(_record("fast-model", prompt_tokens=10, completion_tokens=5, latency_ms=100.0))

    assert ledger.call_count == 3
    assert ledger.total_tokens == 100 + 50 + 300 + 150 + 10 + 5
    assert ledger.mean_latency_ms == pytest.approx((200.0 + 400.0 + 100.0) / 3)

    totals = ledger.totals_per_model()
    primary = totals["primary-model"]
    assert primary.calls == 2
    assert primary.total_tokens == 600
    assert primary.mean_latency_ms == pytest.approx(300.0)
    assert primary.cost_usd is None  # no prices supplied: unknown, not zero

    fast = totals["fast-model"]
    assert fast.calls == 1
    assert fast.total_tokens == 15


def test_p95_latency_is_nearest_rank() -> None:
    ledger = UsageLedger()
    for latency in [100.0, 200.0, 300.0, 400.0, 500.0]:
        ledger.record(_record(latency_ms=latency))

    # Nearest-rank p95 over 5 values: ceil(0.95 * 5) = 5th value.
    assert ledger.p95_latency_ms == 500.0
    assert ledger.mean_latency_ms == pytest.approx(300.0)


def test_total_cost_is_none_when_any_model_is_unpriced() -> None:
    ledger = UsageLedger()
    ledger.record(_record("primary-model", prompt_tokens=1_000_000, completion_tokens=0))
    ledger.record(_record("fast-model", prompt_tokens=1_000_000, completion_tokens=0))

    # Only primary-model is priced: a partial total would understate spend, so None.
    assert ledger.total_cost_usd({"primary-model": (2.0, 8.0)}) is None
    assert ledger.total_cost_usd(
        {"primary-model": (2.0, 8.0), "fast-model": (0.5, 2.0)}
    ) == pytest.approx(2.0 + 0.5)


def test_per_model_cost_is_none_for_unpriced_model_only() -> None:
    ledger = UsageLedger()
    ledger.record(_record("primary-model", prompt_tokens=1_000_000, completion_tokens=0))
    ledger.record(_record("fast-model", prompt_tokens=1_000_000, completion_tokens=0))

    totals = ledger.totals_per_model({"primary-model": (2.0, 8.0)})

    assert totals["primary-model"].cost_usd == pytest.approx(2.0)
    assert totals["fast-model"].cost_usd is None
