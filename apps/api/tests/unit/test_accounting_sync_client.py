"""HTTP client tests for the QuickBooks and MYOB clients — every call driven
through httpx's MockTransport, no network. Covers the token exchange,
429 + Retry-After retries (QuickBooks), MYOB's 403 RateLimitError retries,
pagination, and the hard rules that the journals-equivalent endpoints are
never called (QuickBooks JournalEntry, MYOB JournalTransaction) and that no
write is ever issued.
"""

from __future__ import annotations

import httpx
import pytest

from auditmind_api.accounting_sync.application.exceptions import (
    AccountingApiError,
    AccountingRateLimitedError,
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

QB_CONFIG = QuickBooksClientConfig(
    client_id="qb-client", client_secret="<redacted>", redirect_uri="https://app.example/cb"
)
MYOB_CONFIG = MyobClientConfig(
    client_id="myob-client", client_secret="<redacted>", redirect_uri="https://app.example/cb"
)


async def _no_sleep(_seconds: float) -> None:
    return None


def _json_response(status: int, payload: object, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        headers=headers or {},
        request=httpx.Request("GET", "https://example.invalid"),
    )


def _qb_client(handler, sleeps: list[float] | None = None) -> HttpxQuickBooksApiClient:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(
        transport=transport, base_url="https://sandbox-quickbooks.api.intuit.com"
    )
    return HttpxQuickBooksApiClient(QB_CONFIG, http_client=http_client, sleep=sleep)


def _myob_client(handler, sleeps: list[float] | None = None) -> HttpxMyobApiClient:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport, base_url="https://api.myob.com")
    return HttpxMyobApiClient(MYOB_CONFIG, http_client=http_client, sleep=sleep)


# --- QuickBooks --------------------------------------------------------------


async def test_quickbooks_authorization_url_uses_pkce() -> None:
    client = HttpxQuickBooksApiClient(QB_CONFIG)
    url = client.authorization_url(state="state-1", code_challenge="challenge-1")
    assert url.startswith("https://appcenter.intuit.com/connect/oauth2?")
    assert "code_challenge=challenge-1" in url
    assert "code_challenge_method=S256" in url
    assert "com.intuit.quickbooks.accounting" in url


async def test_quickbooks_exchange_code_returns_tokens() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return _json_response(
            200,
            {
                "access_token": "at-1",
                "refresh_token": "rt-1",
                "expires_in": 3600,
                "x_refresh_token_expires_in": 8640000,
            },
        )

    client = _qb_client(handler)
    tokens = await client.exchange_code(code="code-1", code_verifier="verifier-1")
    assert tokens.access_token == "at-1"
    assert tokens.expires_in_seconds == 3600
    assert tokens.refresh_expires_in_seconds == 8640000
    assert "oauth2/v1/tokens/bearer" in str(seen["url"])


async def test_quickbooks_429_with_retry_after_triggers_backoff_then_success() -> None:
    """A 429 honours Retry-After: the client sleeps for exactly the header
    value, then retries and succeeds — it never hammers the provider."""
    sleeps: list[float] = []
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _json_response(429, {"fault": "throttled"}, headers={"Retry-After": "60"})
        return _json_response(200, {"QueryResponse": {"Invoice": [{"Id": "1"}]}})

    client = _qb_client(handler, sleeps)
    tracker = RateLimitTracker(provider=Provider.QUICKBOOKS)
    result = await client.list_resource(
        access_token="at",
        tenant_id="realm-1",
        resource=SyncResource.INVOICES,
        modified_since=None,
        page=1,
        tracker=tracker,
    )
    assert len(result.items) == 1
    assert calls["n"] == 2
    assert sleeps == [60.0]


async def test_quickbooks_429_persists_after_retries_raises() -> None:
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(429, {"fault": "throttled"}, headers={"Retry-After": "5"})

    client = _qb_client(handler, sleeps)
    tracker = RateLimitTracker(provider=Provider.QUICKBOOKS)
    with pytest.raises(AccountingRateLimitedError):
        await client.list_resource(
            access_token="at",
            tenant_id="realm-1",
            resource=SyncResource.INVOICES,
            modified_since=None,
            page=1,
            tracker=tracker,
        )
    assert len(sleeps) == 3  # MAX_429_RETRIES sleeps, then raise
    assert all(s == 5.0 for s in sleeps)


async def test_quickbooks_journal_entry_is_never_called() -> None:
    """The Journals-equivalent guard: building a JournalEntry query raises
    before any HTTP is made — no request reaches the transport at all."""
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return _json_response(200, {"QueryResponse": {}})

    client = _qb_client(handler)
    with pytest.raises(AccountingApiError, match="not on this sync's allowlist"):
        client.build_query(entity="JournalEntry", modified_since=None, start_position=1)
    with pytest.raises(AccountingApiError, match="not on this sync's allowlist"):
        HttpxQuickBooksApiClient.check_allowed_entity("JournalEntry")
    assert requested == []


async def test_quickbooks_query_uses_last_updated_time_and_pagination() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return _json_response(200, {"QueryResponse": {"Invoice": []}})

    client = _qb_client(handler)
    tracker = RateLimitTracker(provider=Provider.QUICKBOOKS)
    await client.list_resource(
        access_token="at",
        tenant_id="realm-1",
        resource=SyncResource.INVOICES,
        modified_since="2026-11-01T00:00:00Z",
        page=2,
        tracker=tracker,
    )
    url = str(seen["url"])
    assert "LastUpdatedTime" in url
    assert "STARTPOSITION+1001" in url or "STARTPOSITION%201001" in url


# --- MYOB --------------------------------------------------------------------


async def test_myob_authorization_url_requests_granular_scopes() -> None:
    client = HttpxMyobApiClient(MYOB_CONFIG)
    url = client.authorization_url(state="state-1", code_challenge="challenge-1")
    assert url.startswith("https://secure.myob.com/oauth2/account/authorize?")
    assert "sme-company-file" in url
    assert "sme-purchase" in url
    assert "prompt=consent" in url


async def test_myob_403_rate_limit_error_triggers_backoff_then_success() -> None:
    """MYOB signals rate limiting with HTTP 403 + RateLimitError, not 429:
    the client treats it as throttled, backs off, and retries."""
    sleeps: list[float] = []
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _json_response(
                403,
                {
                    "Name": "RateLimitError",
                    "Message": "API key has exceeded the per-second rate limit",
                },
            )
        return _json_response(200, {"Items": [{"UID": "u1"}]})

    client = _myob_client(handler, sleeps)
    tracker = RateLimitTracker(provider=Provider.MYOB)
    result = await client.list_resource(
        access_token="at",
        tenant_id="cf-1",
        resource=SyncResource.BILLS,
        modified_since=None,
        page=1,
        tracker=tracker,
    )
    assert len(result.items) == 1
    assert calls["n"] == 2
    assert sleeps == [1.0]  # exponential backoff, no Retry-After header


async def test_myob_403_without_rate_limit_body_is_not_a_retry() -> None:
    """A 403 that is NOT a rate-limit error (e.g. a real authorisation
    failure) must not be retried as throttling — it fails as an API error."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(403, {"Name": "AuthorisationError", "Message": "denied"})

    client = _myob_client(handler)
    tracker = RateLimitTracker(provider=Provider.MYOB)
    with pytest.raises(AccountingApiError, match="HTTP 403"):
        await client.list_resource(
            access_token="at",
            tenant_id="cf-1",
            resource=SyncResource.BILLS,
            modified_since=None,
            page=1,
            tracker=tracker,
        )


async def test_myob_journal_transaction_is_never_called() -> None:
    """The Journals-equivalent guard for MYOB: the JournalTransaction path
    raises before any HTTP is made — the check is static, so no client or
    transport exists for the call to reach."""
    with pytest.raises(AccountingApiError, match="not on this sync's allowlist"):
        HttpxMyobApiClient.check_allowed_path("/GeneralLedger/JournalTransaction")


async def test_myob_trial_balance_404_is_unknown_not_balanced() -> None:
    """A company file without the trial-balance endpoint answers 404: the
    client returns an empty report so the proof says 'unknown', never
    'balanced'."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(404, {"Name": "NotFound", "Message": "nope"})

    client = _myob_client(handler)
    tracker = RateLimitTracker(provider=Provider.MYOB)
    report = await client.get_trial_balance(access_token="at", tenant_id="cf-1", tracker=tracker)
    assert report == {}


async def test_myob_unconfigured_client_refuses_before_any_call() -> None:
    from auditmind_api.accounting_sync.application.exceptions import (
        AccountingNotConfiguredError,
    )

    client = HttpxMyobApiClient(MyobClientConfig(client_id="", client_secret="", redirect_uri=""))
    with pytest.raises(AccountingNotConfiguredError):
        client.authorization_url(state="s", code_challenge="c")
