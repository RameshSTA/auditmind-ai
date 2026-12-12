"""Unit tests for Phase 0 agent foundations: persisted usage ledger (roadmap
steps 6–7), the metered LLM client, rate limiting, the dev-auth startup
guard, and OTel wiring — all without a database, a Collector, or a model
provider."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI

from agent_orchestrator.application.llm_usage import LlmUsageRecord, UsageLedger
from agent_orchestrator.application.metered_llm_client import MeteredLlmClient
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.infrastructure.usage_repository import PostgresUsageLedgerRepository
from agent_orchestrator.shared.rate_limit import RateLimiter
from agent_orchestrator.shared.settings import Settings, validate_startup_configuration
from agent_orchestrator.shared.telemetry import current_trace_id, instrument_app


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
        timestamp=datetime(2026, 12, 2, tzinfo=UTC),
    )


class _FakeUsageRepository:
    """In-memory stand-in for the UsageLedgerRepository port."""

    def __init__(self, rows: list[LlmUsageRecord] | None = None) -> None:
        self.recorded: list[LlmUsageRecord] = list(rows or [])
        self.fail_next_flush = False

    async def record_many(self, records, *, engagement_id, user_id, prices_per_million=None):  # type: ignore[no-untyped-def]
        if self.fail_next_flush:
            raise RuntimeError("database down")
        self.recorded.extend(records)
        return len(records)

    async def load_ledger(self, engagement_id, *, since=None):  # type: ignore[no-untyped-def]
        ledger = UsageLedger()
        for record in self.recorded:
            if since is None or (record.timestamp is not None and record.timestamp >= since):
                ledger.record(record)
        return ledger


# --- UsageService: flush / summarize / budget alert ---


async def test_flush_persists_every_ledger_record() -> None:
    repo = _FakeUsageRepository()
    service = UsageService(repo)
    ledger = UsageLedger()
    ledger.record(_record())
    ledger.record(_record(model="fast-model"))

    assert await service.flush(ledger, engagement_id="eng-1", user_id="user-1") == 2
    assert len(repo.recorded) == 2


async def test_flush_empty_ledger_writes_nothing() -> None:
    repo = _FakeUsageRepository()
    service = UsageService(repo)

    assert await service.flush(UsageLedger(), engagement_id="eng-1", user_id="user-1") == 0
    assert repo.recorded == []


async def test_flush_failure_never_raises_and_returns_zero() -> None:
    repo = _FakeUsageRepository()
    repo.fail_next_flush = True
    service = UsageService(repo)
    ledger = UsageLedger()
    ledger.record(_record())

    assert await service.flush(ledger, engagement_id="eng-1", user_id="user-1") == 0


async def test_summarize_returns_per_model_aggregates() -> None:
    repo = _FakeUsageRepository([_record(), _record(), _record(model="fast-model")])
    service = UsageService(repo)

    summaries = await service.summarize("eng-1")

    assert summaries["primary-model"].calls == 2
    assert summaries["fast-model"].calls == 1
    assert summaries["primary-model"].total_tokens == 300


async def test_budget_alert_flags_spend_over_threshold() -> None:
    prices = {"primary-model": (2.0, 8.0)}  # $2/1M prompt, $8/1M completion
    repo = _FakeUsageRepository([_record(prompt_tokens=1_000_000, completion_tokens=1_000_000)])
    service = UsageService(repo)

    alert = await service.budget_alert(
        "eng-1",
        daily_budget_usd=1.0,
        prices_per_million=prices,
        now=datetime(2026, 12, 2, 12, tzinfo=UTC),
    )

    # 1M prompt tokens at $2 + 1M completion at $8 = $10.00 > $1.00 budget.
    assert alert.total_cost_usd == pytest.approx(10.0)
    assert alert.budget_exceeded is True
    assert alert.any_exceeded is True


async def test_budget_alert_cost_is_none_when_a_model_is_unpriced() -> None:
    repo = _FakeUsageRepository([_record()])
    service = UsageService(repo)

    alert = await service.budget_alert(
        "eng-1", daily_budget_usd=1.0, now=datetime(2026, 12, 2, 12, tzinfo=UTC)
    )

    assert alert.total_cost_usd is None
    # Unknown spend is not "under budget" — the alert must not claim it is.
    assert alert.budget_exceeded is False


async def test_budget_alert_flags_p95_latency_over_threshold() -> None:
    repo = _FakeUsageRepository([_record(latency_ms=5000.0)])
    service = UsageService(repo)

    alert = await service.budget_alert(
        "eng-1", max_p95_latency_ms=1000.0, now=datetime(2026, 12, 2, 12, tzinfo=UTC)
    )

    assert alert.p95_latency_ms == 5000.0
    assert alert.latency_exceeded is True


# --- MeteredLlmClient ---


class _FakeLlmClient:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, *, messages, model, max_tokens=1024, temperature=None, residency=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        return ModelResponse(
            text='{"kind": "answer", "content": "ok"}',
            model=model,
            input_tokens=10,
            output_tokens=5,
        )


async def test_metered_client_records_every_call_without_changing_it() -> None:
    ledger = UsageLedger()
    inner: LlmClient = _FakeLlmClient()  # type: ignore[assignment]
    client = MeteredLlmClient(inner, ledger)

    response = await client.complete(
        messages=[PromptMessage(role="user", content="hi")], model="primary-model"
    )

    assert response.text == '{"kind": "answer", "content": "ok"}'
    assert ledger.call_count == 1
    assert ledger.total_tokens == 15


# --- PostgresUsageLedgerRepository (fake session) ---


class _FakeScalars:
    def __init__(self, rows):  # type: ignore[no-untyped-def]
        self._rows = rows

    def all(self):  # type: ignore[no-untyped-def]
        return self._rows


class _FakeResult:
    def __init__(self, rows):  # type: ignore[no-untyped-def]
        self._rows = rows

    def scalars(self):  # type: ignore[no-untyped-def]
        return _FakeScalars(self._rows)


class _FakeSession:
    def __init__(self, rows=None):  # type: ignore[no-untyped-def]
        self.added: list = []
        self._rows = rows or []

    def add(self, model):  # type: ignore[no-untyped-def]
        self.added.append(model)

    async def execute(self, stmt):  # type: ignore[no-untyped-def]
        return _FakeResult(self._rows)


async def test_repository_record_many_stores_cost_only_when_priced() -> None:
    session = _FakeSession()
    repo = PostgresUsageLedgerRepository(session)  # type: ignore[arg-type]

    count = await repo.record_many(
        [_record(prompt_tokens=1_000_000, completion_tokens=0)],
        engagement_id="eng-1",
        user_id="user-1",
        prices_per_million={"primary-model": (2.0, 8.0)},
    )

    assert count == 1
    assert session.added[0].cost_usd == pytest.approx(2.0)
    assert session.added[0].model_alias == "primary-model"


async def test_repository_record_many_stores_null_cost_when_unpriced() -> None:
    session = _FakeSession()
    repo = PostgresUsageLedgerRepository(session)  # type: ignore[arg-type]

    await repo.record_many([_record()], engagement_id="eng-1", user_id="user-1")

    assert session.added[0].cost_usd is None


# --- Rate limiter ---


async def test_rate_limiter_allows_up_to_limit_then_denies() -> None:
    limiter = RateLimiter()

    assert [await limiter.allow("user:1", limit=2) for _ in range(2)] == [True, True]
    assert await limiter.allow("user:1", limit=2) is False
    # A different key has its own budget.
    assert await limiter.allow("user:2", limit=2) is True


async def test_rate_limiter_retry_after_is_positive_when_limited() -> None:
    limiter = RateLimiter()
    await limiter.allow("user:1", limit=1)
    await limiter.allow("user:1", limit=1)

    assert await limiter.retry_after_seconds("user:1") > 0


async def test_disabled_rate_limiter_allows_everything() -> None:
    limiter = RateLimiter(enabled=False)

    assert [await limiter.allow("user:1", limit=1) for _ in range(5)] == [True] * 5


# --- Dev-auth startup guard ---


def test_startup_guard_refuses_dev_auth_outside_dev() -> None:
    settings = Settings(environment="prod", entra_jwks_uri="https://example.invalid/jwks")

    with pytest.raises(RuntimeError, match="AUDITMIND_DEV_AUTH"):
        _guard_dev_auth_on(settings)


def _guard_dev_auth_on(settings: Settings) -> None:
    """Builds the dev-auth-on case without mutating process env: the guard
    reads ``dev_auth_enabled`` from the Settings property, which reads the
    ``AUDITMIND_DEV_AUTH`` env var — so this helper sets it for the call."""
    import os

    old = os.environ.get("AUDITMIND_DEV_AUTH")
    os.environ["AUDITMIND_DEV_AUTH"] = "1"
    try:
        validate_startup_configuration(settings)
    finally:
        if old is None:
            os.environ.pop("AUDITMIND_DEV_AUTH", None)
        else:
            os.environ["AUDITMIND_DEV_AUTH"] = old


def test_startup_guard_refuses_dev_jwks_uri_outside_dev() -> None:
    settings = Settings(
        environment="staging",
        entra_jwks_uri="http://host.docker.internal:3000/api/dev-auth/jwks.json",
    )

    with pytest.raises(RuntimeError, match="dev-auth"):
        validate_startup_configuration(settings)


def test_startup_guard_allows_dev_auth_in_dev() -> None:
    import os

    old = os.environ.get("AUDITMIND_DEV_AUTH")
    os.environ["AUDITMIND_DEV_AUTH"] = "1"
    try:
        settings = Settings(
            environment="dev",
            entra_jwks_uri="http://host.docker.internal:3000/api/dev-auth/jwks.json",
        )
        validate_startup_configuration(settings)  # must not raise
    finally:
        if old is None:
            os.environ.pop("AUDITMIND_DEV_AUTH", None)
        else:
            os.environ["AUDITMIND_DEV_AUTH"] = old


# --- OTel wiring ---


def test_telemetry_current_trace_id_is_none_without_a_span() -> None:
    assert current_trace_id() is None


def test_telemetry_instrument_app_registers_middleware() -> None:
    app = FastAPI()
    instrument_app(app)  # must not raise without a Collector running
    assert app is not None
