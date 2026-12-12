"""Unit tests for Phase 0 API foundations: the deduplicated shared audit
recorder, rate limiting, the dev-auth startup guard, and the 429 error
envelope — all without a database."""

from __future__ import annotations

import pytest
from fastapi import Request

from auditmind_api.investigations.infrastructure.audit_recorder import (
    PostgresAuditTrailRecorder as InvestigationsRecorder,
)
from auditmind_api.reporting.infrastructure.audit_recorder import (
    PostgresAuditTrailRecorder as ReportingRecorder,
)
from auditmind_api.risk.infrastructure.audit_recorder import (
    PostgresAuditTrailRecorder as RiskRecorder,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.errors import RateLimitError, auditmind_error_handler
from auditmind_api.shared.rate_limit import RateLimiter
from auditmind_api.shared.settings import Settings, validate_startup_configuration


class _FakeResult:
    def __init__(self, value: object = None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value


class _FakeSession:
    def __init__(self) -> None:
        self.executed: list[tuple[object, dict]] = []

    async def execute(self, statement, params=None):  # type: ignore[no-untyped-def]
        self.executed.append((statement, params or {}))
        # The recorder first reads the latest hashed entry (to chain onto);
        # the fake has none, so the chain starts at the genesis hash.
        if "SELECT" in str(statement):
            return _FakeResult(None)
        return None


async def test_shared_audit_recorder_inserts_one_event_row() -> None:
    session = _FakeSession()
    recorder = PostgresAuditTrailRecorder(session)  # type: ignore[arg-type]

    await recorder.record(
        engagement_id="eng-1",
        actor_id="user-1",
        action="finding.confirmed",
        subject_type="finding",
        subject_id="f-1",
        before_state={"status": "draft"},
        after_state={"status": "confirmed"},
    )

    assert len(session.executed) == 3
    lock_statement, lock_params = session.executed[0]
    assert "pg_advisory_xact_lock" in str(lock_statement)
    assert lock_params["key"] == "audit_trail:eng-1"
    select_statement, _ = session.executed[1]
    assert "SELECT entry_hash FROM audit_trail.events" in str(select_statement)
    assert "FOR UPDATE" not in str(select_statement)
    statement, params = session.executed[2]
    assert "INSERT INTO audit_trail.events" in str(statement)
    assert params["engagement_id"] == "eng-1"
    assert params["action"] == "finding.confirmed"
    assert params["after_state"] == '{"status": "confirmed"}'
    assert params["prev_hash"] == "0" * 64
    assert isinstance(params["entry_hash"], str) and len(params["entry_hash"]) == 64
    assert params["occurred_at"] is not None


async def test_per_context_recorders_are_the_shared_implementation() -> None:
    """The three per-context modules are thin re-exports, not copies — the
    deduplication Phase 0 promised. If a copy drifts back in, this fails."""
    assert InvestigationsRecorder is PostgresAuditTrailRecorder
    assert ReportingRecorder is PostgresAuditTrailRecorder
    assert RiskRecorder is PostgresAuditTrailRecorder


async def test_rate_limiter_allows_up_to_limit_then_denies() -> None:
    limiter = RateLimiter()

    assert [await limiter.allow("user:1", limit=2) for _ in range(2)] == [True, True]
    assert await limiter.allow("user:1", limit=2) is False
    assert await limiter.allow("user:2", limit=2) is True


async def test_rate_limiter_retry_after_is_positive_when_limited() -> None:
    limiter = RateLimiter()
    await limiter.allow("user:1", limit=1)
    await limiter.allow("user:1", limit=1)

    assert await limiter.retry_after_seconds("user:1") > 0


async def test_disabled_rate_limiter_allows_everything() -> None:
    limiter = RateLimiter(enabled=False)

    assert [await limiter.allow("user:1", limit=1) for _ in range(5)] == [True] * 5


def test_startup_guard_refuses_dev_auth_outside_dev() -> None:
    settings = Settings(
        environment="prod",
        entra_jwks_uri="https://example.invalid/jwks",
        dev_auth_enabled=True,
    )

    with pytest.raises(RuntimeError, match="AUDITMIND_DEV_AUTH"):
        validate_startup_configuration(settings)


def test_startup_guard_refuses_dev_jwks_uri_outside_dev() -> None:
    settings = Settings(
        environment="staging",
        entra_jwks_uri="http://host.docker.internal:3000/api/dev-auth/jwks.json",
    )

    with pytest.raises(RuntimeError, match="dev-auth"):
        validate_startup_configuration(settings)


def test_startup_guard_allows_dev_auth_in_dev() -> None:
    settings = Settings(
        environment="dev",
        entra_jwks_uri="http://host.docker.internal:3000/api/dev-auth/jwks.json",
        dev_auth_enabled=True,
    )
    validate_startup_configuration(settings)  # must not raise


async def test_rate_limit_error_maps_to_429_with_retry_after() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/v1/me", "headers": []})
    exc = RateLimitError("Slow down.", retry_after_seconds=42.0)

    response = await auditmind_error_handler(request, exc)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "42"
