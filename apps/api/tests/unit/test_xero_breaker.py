"""Circuit-breaker behaviour of the Xero client: only "Xero is down" (transport error, 5xx) trips
it. A 4xx or a 429 means Xero answered, so it must not."""

from __future__ import annotations

import httpx
import pytest

from auditmind_api.shared.resilience import CircuitBreaker, CircuitOpenError, CircuitState
from auditmind_api.xero_sync.application.exceptions import XeroApiError, XeroUnavailableError
from auditmind_api.xero_sync.domain.entities import SyncResource, XeroTier
from auditmind_api.xero_sync.domain.rate_limits import RateLimitTracker
from auditmind_api.xero_sync.infrastructure.xero_client import (
    HttpxXeroApiClient,
    XeroClientConfig,
)

CONFIG = XeroClientConfig(
    client_id="client-id", client_secret="client-secret", redirect_uri="https://app.example/cb"
)


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(handler, breaker: CircuitBreaker) -> HttpxXeroApiClient:  # type: ignore[no-untyped-def]
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.xero.com"
    )
    return HttpxXeroApiClient(CONFIG, http_client=http_client, sleep=_no_sleep, breaker=breaker)


async def _list(client: HttpxXeroApiClient) -> object:
    return await client.list_resource(
        access_token="t",
        tenant_id="tenant",
        resource=SyncResource.INVOICES,
        modified_since=None,
        page=1,
        tracker=RateLimitTracker(),
        tier=XeroTier.STARTER,
    )


def _breaker(threshold: int = 2) -> CircuitBreaker:
    return CircuitBreaker(
        "xero-test",
        failure_threshold=threshold,
        is_failure=lambda exc: isinstance(exc, XeroUnavailableError),
    )


async def test_5xx_opens_the_breaker_and_then_fails_fast() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, request=request)

    breaker = _breaker(threshold=2)
    client = _client(handler, breaker)
    for _ in range(2):
        with pytest.raises(XeroUnavailableError):
            await _list(client)
    assert breaker.state is CircuitState.OPEN

    with pytest.raises(CircuitOpenError):
        await _list(client)
    assert calls == 2  # the third call never reached the network


async def test_transport_error_counts_as_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    breaker = _breaker(threshold=1)
    with pytest.raises(XeroUnavailableError):
        await _list(_client(handler, breaker))
    assert breaker.state is CircuitState.OPEN


async def test_4xx_does_not_trip_the_breaker() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    breaker = _breaker(threshold=1)
    client = _client(handler, breaker)
    for _ in range(3):
        with pytest.raises(XeroApiError) as info:
            await _list(client)
        assert not isinstance(info.value, XeroUnavailableError)
    assert breaker.state is CircuitState.CLOSED
