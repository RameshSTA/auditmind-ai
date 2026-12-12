"""Unit tests for the Wave 1 hard budget cap and fallback-aware usage ledger.

The cap is enforced in two places and both are tested here without a database or a model
provider: the :class:`BudgetGuard` reading spend from the usage service, and the
:class:`BudgetGuardedLlmClient` refusing the call before any provider is contacted. The
ledger test proves a fallback call is countable — the degraded-mode count the UI shows.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent_orchestrator.application.budget_guard import BudgetGuard
from agent_orchestrator.application.budget_guarded_llm_client import BudgetGuardedLlmClient
from agent_orchestrator.domain.entities import PromptMessage
from agent_orchestrator.domain.usage import LlmUsageRecord, UsageLedger
from agent_orchestrator.shared.errors import BudgetExceededError
from tests.conftest import FakeLlmClient


class _FakeUsageService:
    """Stand-in for :class:`UsageService` — spend is whatever the test sets."""

    def __init__(self, spend: float | None) -> None:
        self.spend = spend
        self.calls = 0

    async def spend_in_window(self, engagement_id: str, *, since, prices_per_million=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.spend


@pytest.fixture
def guard() -> BudgetGuard:
    return BudgetGuard(_FakeUsageService(0.10), prices_per_million={})


async def test_guard_allows_calls_under_budget(guard: BudgetGuard) -> None:
    await guard.check("e1", daily_budget_usd=1.00)


async def test_guard_refuses_calls_over_budget() -> None:
    guard = BudgetGuard(_FakeUsageService(1.50), prices_per_million={})
    with pytest.raises(BudgetExceededError, match="Daily LLM budget exceeded"):
        await guard.check("e1", daily_budget_usd=1.00)


async def test_guard_fails_closed_when_spend_cannot_be_priced() -> None:
    guard = BudgetGuard(_FakeUsageService(None), prices_per_million={})
    with pytest.raises(BudgetExceededError, match="cannot be priced"):
        await guard.check("e1", daily_budget_usd=1.00)
    # ... unless the caller explicitly accepts unknown cost.
    await guard.check("e1", daily_budget_usd=1.00, allow_unpriced=True)


async def test_guard_caches_the_check_within_the_interval() -> None:
    service = _FakeUsageService(0.10)
    guard = BudgetGuard(service, prices_per_million={}, min_check_interval_seconds=60.0)
    await guard.check("e1", daily_budget_usd=1.00)
    await guard.check("e1", daily_budget_usd=1.00)
    assert service.calls == 1  # the second check re-used the cached total


async def test_guarded_client_refuses_before_contacting_the_provider() -> None:
    inner = FakeLlmClient(responses=["answer"])
    guard = BudgetGuard(_FakeUsageService(5.00), prices_per_million={})
    client = BudgetGuardedLlmClient(inner, guard, engagement_id="e1", daily_budget_usd=1.00)
    with pytest.raises(BudgetExceededError):
        await client.complete(
            messages=[PromptMessage(role="user", content="hi")], model="audit-primary"
        )
    assert inner.calls == []  # no token was spent after the cap was hit


async def test_guarded_client_passes_calls_through_under_budget(
    guard: BudgetGuard,
) -> None:
    inner = FakeLlmClient(responses=["answer"])
    client = BudgetGuardedLlmClient(inner, guard, engagement_id="e1", daily_budget_usd=1.00)
    response = await client.complete(
        messages=[PromptMessage(role="user", content="hi")], model="audit-primary"
    )
    assert response.text == "answer"
    assert len(inner.calls) == 1


def test_usage_ledger_counts_fallback_calls_per_model() -> None:
    ledger = UsageLedger()
    prices = {"audit-primary": (2.00, 10.00), "audit-cheap": (0.10, 0.50)}
    for i in range(3):
        ledger.record(
            LlmUsageRecord(
                model_alias="audit-cheap",
                prompt_tokens=100,
                completion_tokens=50,
                latency_ms=120.0,
                timestamp=datetime.now(UTC),
                fallback_used=(i == 0),
                fallback_model="audit-primary" if i == 0 else None,
            )
        )
    summaries = ledger.totals_per_model(prices)
    assert summaries["audit-cheap"].calls == 3
    assert summaries["audit-cheap"].fallback_calls == 1
    assert summaries["audit-cheap"].cost_usd is not None


def test_llm_metrics_functions_never_raise_without_a_provider() -> None:
    """The OTel instruments are no-ops until ``configure_providers`` runs — recording a
    call or spend must never raise (and must never start an exporter) in tests."""
    from agent_orchestrator.shared.llm_metrics import record_llm_call, record_llm_spend

    record_llm_call(
        model_alias="audit-primary",
        engagement_id="e1",
        latency_ms=123.4,
        fallback_used=True,
    )
    record_llm_spend(model_alias="audit-primary", engagement_id="e1", cost_usd=0.01)
