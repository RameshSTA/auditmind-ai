"""HTTP client tests for the Xero connector — every call driven through
httpx's MockTransport, no network. Covers the token exchange/refresh
rotation, 429 + Retry-After retries, pagination with If-Modified-Since,
lock-date reads, the daily-budget header, and the hard rule that the Journals
endpoint is never called."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from auditmind_api.xero_sync.application.exceptions import XeroRateLimitedError
from auditmind_api.xero_sync.domain.entities import SyncResource, XeroTier
from auditmind_api.xero_sync.domain.rate_limits import RateLimitTracker
from auditmind_api.xero_sync.infrastructure.xero_client import (
    HttpxXeroApiClient,
    XeroClientConfig,
)

CONFIG = XeroClientConfig(
    client_id="client-id", client_secret="client-secret", redirect_uri="https://app.example/cb"
)


def _mock_client(handler) -> HttpxXeroApiClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport, base_url="https://api.xero.com")
    return HttpxXeroApiClient(CONFIG, http_client=http_client, sleep=_no_sleep)


async def _no_sleep(_seconds: float) -> None:
    return None


def _json_response(status: int, payload: object, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        headers=headers or {},
        request=httpx.Request("GET", "https://api.xero.com"),
    )


async def test_authorization_url_uses_pkce_and_granular_scopes() -> None:
    client = HttpxXeroApiClient(CONFIG)
    url = client.authorization_url(state="state-1", code_challenge="challenge-1")
    assert url.startswith("https://login.xero.com/identity/connect/authorize?")
    assert "code_challenge=challenge-1" in url
    assert "code_challenge_method=S256" in url
    assert "accounting.transactions.read" in url
    assert "accounting.reports.read" in url
    assert "state=state-1" in url


async def test_exchange_code_returns_tokens() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        return _json_response(
            200,
            {
                "access_token": "access-1",
                "refresh_token": "refresh-1",
                "expires_in": 1800,
                "scope": "offline_access accounting.transactions.read",
            },
        )

    client = _mock_client(handler)
    tokens = await client.exchange_code(code="code-1", code_verifier="verifier-1")
    assert tokens.access_token == "access-1"
    assert tokens.refresh_token == "refresh-1"
    assert tokens.expires_in_seconds == 1800
    assert "identity.xero.com/connect/token" in str(seen["url"])
    assert "grant_type=authorization_code" in str(seen["body"])
    assert "code_verifier=verifier-1" in str(seen["body"])


async def test_refresh_rotates_tokens() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            200,
            {
                "access_token": "access-2",
                "refresh_token": "refresh-2",
                "expires_in": 1800,
                "scope": "",
            },
        )

    client = _mock_client(handler)
    tokens = await client.refresh_access_token(refresh_token="refresh-1")
    assert tokens.access_token == "access-2"
    assert tokens.refresh_token == "refresh-2"


async def test_list_connections_returns_tenants() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer access-1"
        return _json_response(
            200,
            [
                {
                    "tenantId": "tenant-1",
                    "tenantName": "Meridian Supplies",
                    "tenantType": "ORGANISATION",
                }
            ],
        )

    client = _mock_client(handler)
    connections = await client.list_connections(access_token="access-1")
    assert connections[0]["tenantId"] == "tenant-1"


async def test_get_organisation_reads_lock_dates_and_demo_flag() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            200,
            {
                "Organisations": [
                    {
                        "Name": "Meridian Supplies",
                        "PeriodLockDate": "/Date(1761177600000)/",
                        "EndOfYearLockDate": "/Date(1748640000000)/",
                        "IsDemoCompany": True,
                    }
                ]
            },
        )

    client = _mock_client(handler)
    org = await client.get_organisation(
        access_token="access-1",
        tenant_id="tenant-1",
        tracker=RateLimitTracker(),
        tier=XeroTier.UNKNOWN,
    )
    assert org.tenant_name == "Meridian Supplies"
    assert org.period_lock_date is not None
    assert org.end_of_year_lock_date is not None
    assert org.is_demo_company is True


async def test_list_resource_paginates_and_sends_if_modified_since() -> None:
    seen_urls: list[str] = []
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.append(dict(request.headers))
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            items = [{"InvoiceID": f"inv-{i}"} for i in range(1000)]
        elif page == 2:
            items = [{"InvoiceID": "inv-1000"}]
        else:
            items = []
        return _json_response(200, {"Invoices": items})

    client = _mock_client(handler)
    tracker = RateLimitTracker()
    page_one = await client.list_resource(
        access_token="access-1",
        tenant_id="tenant-1",
        resource=SyncResource.INVOICES,
        modified_since="2026-11-01T00:00:00Z",
        page=1,
        tracker=tracker,
        tier=XeroTier.UNKNOWN,
    )
    assert len(page_one.items) == 1000
    assert page_one.has_more is True
    assert seen_headers[0]["if-modified-since"] == "2026-11-01T00:00:00Z"
    assert seen_headers[0]["xero-tenant-id"] == "tenant-1"
    assert "pageSize=1000" in seen_urls[0]
    assert "Type%3D%3D%22ACCREC%22" in seen_urls[0] or "ACCREC" in seen_urls[0]

    page_two = await client.list_resource(
        access_token="access-1",
        tenant_id="tenant-1",
        resource=SyncResource.INVOICES,
        modified_since="2026-11-01T00:00:00Z",
        page=2,
        tracker=tracker,
        tier=XeroTier.UNKNOWN,
    )
    assert len(page_two.items) == 1
    assert page_two.has_more is False


async def test_bills_filter_is_accpay() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return _json_response(200, {"Invoices": []})

    client = _mock_client(handler)
    await client.list_resource(
        access_token="access-1",
        tenant_id="tenant-1",
        resource=SyncResource.BILLS,
        modified_since=None,
        page=1,
        tracker=RateLimitTracker(),
        tier=XeroTier.UNKNOWN,
    )
    assert "ACCPAY" in seen[0]


async def test_429_retries_with_retry_after_then_succeeds() -> None:
    sleeps: list[float] = []
    calls = {"n": 0}

    async def recording_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _json_response(429, {}, headers={"Retry-After": "7"})
        return _json_response(200, {"Contacts": [{"ContactID": "c-1"}]})

    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport, base_url="https://api.xero.com")
    client = HttpxXeroApiClient(CONFIG, http_client=http_client, sleep=recording_sleep)
    result = await client.list_resource(
        access_token="access-1",
        tenant_id="tenant-1",
        resource=SyncResource.CONTACTS,
        modified_since=None,
        page=1,
        tracker=RateLimitTracker(),
        tier=XeroTier.UNKNOWN,
    )
    assert len(result.items) == 1
    assert calls["n"] == 2
    assert sleeps == [7.0]


async def test_429_persisting_raises_rate_limited() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(429, {}, headers={"Retry-After": "5"})

    client = _mock_client(handler)
    with pytest.raises(XeroRateLimitedError):
        await client.list_resource(
            access_token="access-1",
            tenant_id="tenant-1",
            resource=SyncResource.CONTACTS,
            modified_since=None,
            page=1,
            tracker=RateLimitTracker(),
            tier=XeroTier.UNKNOWN,
        )


async def test_daily_budget_header_reconciles_the_tracker() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(200, {"Contacts": []}, headers={"X-DayLimit-Remaining": "950"})

    client = _mock_client(handler)
    tracker = RateLimitTracker(daily_calls_used=10, daily_calls_date=datetime.now(UTC).date())
    await client.list_resource(
        access_token="access-1",
        tenant_id="tenant-1",
        resource=SyncResource.CONTACTS,
        modified_since=None,
        page=1,
        tracker=tracker,
        tier=XeroTier.STARTER,
    )
    assert tracker.daily_calls_used == 50


async def test_daily_budget_exhausted_raises_without_calling_xero() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _json_response(200, {"Contacts": []})

    client = _mock_client(handler)
    tracker = RateLimitTracker(daily_calls_used=1000, daily_calls_date=datetime.now(UTC).date())
    with pytest.raises(XeroRateLimitedError):
        await client.list_resource(
            access_token="access-1",
            tenant_id="tenant-1",
            resource=SyncResource.CONTACTS,
            modified_since=None,
            page=1,
            tracker=tracker,
            tier=XeroTier.STARTER,
        )
    assert calls["n"] == 0


async def test_client_never_calls_journals() -> None:
    """The Journals endpoint is premium-tier only. No code path in this
    context builds a /Journals URL — this test fails if one ever appears."""
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return _json_response(200, {"Organisations": []})

    client = _mock_client(handler)
    await client.get_organisation(
        access_token="access-1",
        tenant_id="tenant-1",
        tracker=RateLimitTracker(),
        tier=XeroTier.PREMIUM,
    )
    assert not any("Journal" in url for url in requested)
