"""MYOB and QuickBooks clients: transient provider failures are retried with backoff, and a
provider that stays down opens a circuit breaker so later calls fail fast."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from auditmind_api.accounting_sync.application.exceptions import (
    AccountingApiError,
    AccountingUnavailableError,
)
from auditmind_api.accounting_sync.domain.entities import Provider, SyncResource
from auditmind_api.accounting_sync.domain.rate_limits import RateLimitTracker
from auditmind_api.accounting_sync.infrastructure.myob_client import (
    HttpxMyobApiClient,
    MyobClientConfig,
)
from auditmind_api.accounting_sync.infrastructure.quickbooks_client import (
    HttpxQuickBooksApiClient,
    QuickBooksClientConfig,
)
from auditmind_api.shared.resilience import CircuitBreaker, CircuitOpenError, CircuitState

Handler = Callable[[httpx.Request], httpx.Response]
QB = QuickBooksClientConfig(client_id="id", client_secret="s", redirect_uri="https://a/cb")
MYOB = MyobClientConfig(client_id="id", client_secret="s", redirect_uri="https://a/cb")


def _breaker(name: str) -> CircuitBreaker:
    return CircuitBreaker(
        name,
        failure_threshold=3,
        recovery_timeout_seconds=30.0,
        is_failure=lambda exc: isinstance(exc, AccountingUnavailableError),
    )


def _client(kind: str, handler: Handler, sleeps: list[float], breaker: CircuitBreaker):
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://x.test")
    if kind == "qb":
        return HttpxQuickBooksApiClient(QB, http_client=http, sleep=sleep, breaker=breaker)
    return HttpxMyobApiClient(MYOB, http_client=http, sleep=sleep, breaker=breaker)


async def _list(client, kind: str):
    tracker = RateLimitTracker(provider=Provider.QUICKBOOKS if kind == "qb" else Provider.MYOB)
    return await client.list_resource(
        access_token="at",
        tenant_id="t",
        resource=SyncResource.INVOICES,
        modified_since=None,
        page=1,
        tracker=tracker,
    )


def _ok(kind: str) -> httpx.Response:
    body = (
        {"QueryResponse": {"Invoice": [{"Id": "1"}]}} if kind == "qb" else {"Items": [{"UID": "1"}]}
    )
    return httpx.Response(200, json=body)


@pytest.mark.parametrize("kind", ["qb", "myob"])
async def test_a_5xx_is_retried_and_then_succeeds(kind: str) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else _ok(kind)

    sleeps: list[float] = []
    result = await _list(_client(kind, handler, sleeps, _breaker(kind)), kind)
    assert len(result.items) == 1
    assert calls["n"] == 3 and len(sleeps) == 2  # two backoff waits, then success


@pytest.mark.parametrize("kind", ["qb", "myob"])
async def test_a_network_error_is_retried(kind: str) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return _ok(kind)

    result = await _list(_client(kind, handler, [], _breaker(kind)), kind)
    assert len(result.items) == 1 and calls["n"] == 2


@pytest.mark.parametrize("kind", ["qb", "myob"])
async def test_a_4xx_is_not_retried(kind: str) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400)

    with pytest.raises(AccountingApiError) as info:
        await _list(_client(kind, handler, [], _breaker(kind)), kind)
    assert not isinstance(info.value, AccountingUnavailableError)
    assert calls["n"] == 1


@pytest.mark.parametrize("kind", ["qb", "myob"])
async def test_persistent_outage_opens_the_breaker_and_then_fails_fast(kind: str) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500)

    breaker = _breaker(kind)
    client = _client(kind, handler, [], breaker)
    with pytest.raises(AccountingUnavailableError):
        await _list(client, kind)  # 3 attempts = 3 failures = threshold
    assert breaker.state == CircuitState.OPEN
    before = calls["n"]
    with pytest.raises(CircuitOpenError):
        await _list(client, kind)
    assert calls["n"] == before  # no request reached the provider


@pytest.mark.parametrize(
    "value", ["2026-11-01T00:00:00Z", "2026-11-01T10:30:00+10:00", "2026-11-01"]
)
def test_quickbooks_query_accepts_iso_timestamps(value: str) -> None:
    query = HttpxQuickBooksApiClient.build_query(
        entity="Invoice", modified_since=value, start_position=1
    )
    assert f"'{value}'" in query


@pytest.mark.parametrize("value", ["' OR Id > '0", "2026-11-01'; DROP", "yesterday", "1 AND 1=1"])
def test_quickbooks_query_rejects_anything_that_is_not_a_timestamp(value: str) -> None:
    with pytest.raises(AccountingApiError):
        HttpxQuickBooksApiClient.build_query(
            entity="Invoice", modified_since=value, start_position=1
        )
