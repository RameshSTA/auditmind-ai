"""Xero HTTP client — Accounting API, read-only.

Real calls against the documented endpoints (developer.xero.com), no live
call ever made from this codebase without credentials (none exist here):

- Authorisation: ``GET https://login.xero.com/identity/connect/authorize``
  (PKCE S256: ``code_challenge`` + ``code_challenge_method=S256``).
- Token exchange / refresh: ``POST https://identity.xero.com/connect/token``
  (client credentials via HTTP Basic auth; refresh rotates both tokens).
- Tenants: ``GET https://api.xero.com/connections``; every Accounting API
  call carries the tenant id in the ``xero-tenant-id`` header.
- Organisation: ``GET /api.xro/2.0/Organisation`` — lock dates
  (``PeriodLockDate`` / ``EndOfYearLockDate``) and ``IsDemoCompany``.
- Resources: ``GET /api.xro/2.0/<Resource>`` with ``page`` /
  ``pageSize=1000`` and ``If-Modified-Since`` for deltas.

Limits (verified live 2026-12-03, developer.xero.com/faq/limits): 5
concurrent, 60/min, 1,000/day (Starter/free) or 5,000/day (higher plans) per
organisation, 10,000/min per app; 429 + ``Retry-After``; the
``X-DayLimit-Remaining`` header reconciles the daily count. The client
enforces the per-minute budget by waiting for the window to roll over and
retries a 429 up to 3 times; a day-budget overrun raises instead of waiting
until tomorrow.

Deliberately absent: any ``/Journals`` call — the Journals endpoint is
premium/Advanced-tier only and is never called from this context.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from auditmind_api.shared.resilience import CircuitBreaker
from auditmind_api.xero_sync.application.exceptions import (
    XeroApiError,
    XeroRateLimitedError,
    XeroUnavailableError,
)
from auditmind_api.xero_sync.domain.entities import SyncResource, XeroTier
from auditmind_api.xero_sync.domain.ports import (
    OrganisationInfo,
    PagedResult,
    TokenResponse,
)
from auditmind_api.xero_sync.domain.rate_limits import (
    MAX_429_RETRIES,
    MAX_CONCURRENT_REQUESTS,
    MAX_PAGE_SIZE,
    RateLimitTracker,
    retry_delay_seconds,
)
from auditmind_api.xero_sync.domain.sync import (
    API_BASE_URL,
    SCOPES,
    parse_xero_date,
    resource_path,
)

AUTHORIZE_URL = "https://login.xero.com/identity/connect/authorize"
TOKEN_URL = "https://identity.xero.com/connect/token"
CONNECTIONS_URL = "https://api.xero.com/connections"

SleepFn = Callable[[float], Awaitable[None]]


# One breaker for all Xero calls in this process: 5 consecutive "Xero is down" failures open it
# for 30 s, so a Xero outage fails fast (503 + Retry-After) instead of tying up sync workers.
xero_breaker = CircuitBreaker(
    "xero",
    failure_threshold=5,
    recovery_timeout_seconds=30.0,
    is_failure=lambda exc: isinstance(exc, XeroUnavailableError),
)


@dataclass(frozen=True)
class XeroClientConfig:
    client_id: str
    client_secret: str
    redirect_uri: str

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)


class HttpxXeroApiClient:
    """Config-gated Xero client. ``http_client`` is injectable so tests drive
    every call through httpx's ``MockTransport`` without touching the
    network; ``sleep`` is injectable so 429/backoff tests never wait."""

    def __init__(
        self,
        config: XeroClientConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: SleepFn | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._config = config
        self._breaker = breaker or xero_breaker
        self._http_client = http_client
        self._sleep = sleep or asyncio.sleep
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    def _require_configured(self) -> None:
        if not self._config.is_configured:
            from auditmind_api.xero_sync.application.exceptions import (
                XeroNotConfiguredError,
            )

            raise XeroNotConfiguredError(
                "Xero is not configured: set AUDITMIND_XERO_CLIENT_ID, "
                "AUDITMIND_XERO_CLIENT_SECRET and AUDITMIND_XERO_REDIRECT_URI "
                "(or the matching Key Vault secrets)."
            )

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        """The OAuth2 authorisation URL to redirect the user to (PKCE S256).
        Pure URL building — refuses when credentials are absent entirely."""
        self._require_configured()
        query = urlencode(
            {
                "client_id": self._config.client_id,
                "redirect_uri": self._config.redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def _client(self) -> httpx.AsyncClient:
        return self._http_client or httpx.AsyncClient(timeout=30.0)

    def _basic_auth(self) -> str:
        credentials = base64.b64encode(
            f"{self._config.client_id}:{self._config.client_secret}".encode()
        ).decode()
        return f"Basic {credentials}"

    async def _post_token(self, data: dict[str, str]) -> TokenResponse:
        self._require_configured()
        client = await self._client()
        try:
            response = await client.post(
                TOKEN_URL,
                data=data,
                headers={"Authorization": self._basic_auth()},
            )
        except httpx.HTTPError as exc:
            raise XeroApiError(f"Xero token request could not reach {TOKEN_URL}: {exc}") from exc
        if response.status_code != 200:
            raise XeroApiError(f"Xero token request failed with HTTP {response.status_code}.")
        payload = response.json()
        return TokenResponse(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]),
            expires_in_seconds=int(payload.get("expires_in", 1800)),
            scope=str(payload.get("scope", "")),
        )

    async def exchange_code(self, *, code: str, code_verifier: str) -> TokenResponse:
        return await self._post_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._config.redirect_uri,
                "code_verifier": code_verifier,
            }
        )

    async def refresh_access_token(self, *, refresh_token: str) -> TokenResponse:
        return await self._post_token(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def list_connections(self, *, access_token: str) -> list[dict[str, Any]]:
        self._require_configured()
        client = await self._client()
        try:
            response = await client.get(
                CONNECTIONS_URL,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise XeroApiError(
                f"Xero connections request could not reach {CONNECTIONS_URL}: {exc}"
            ) from exc
        if response.status_code != 200:
            raise XeroApiError(f"Xero connections request failed with HTTP {response.status_code}.")
        return response.json()  # type: ignore[no-any-return]

    async def get_organisation(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker, tier: XeroTier
    ) -> OrganisationInfo:
        payload = await self._get_with_limits(
            f"{API_BASE_URL}/Organisation",
            access_token=access_token,
            tenant_id=tenant_id,
            params={},
            headers={
                "Authorization": f"Bearer {access_token}",
                "xero-tenant-id": tenant_id,
                "Accept": "application/json",
            },
            tracker=tracker,
            tier=tier,
        )
        organisations = payload.get("Organisations", [])
        org = organisations[0] if organisations else {}
        return OrganisationInfo(
            tenant_name=str(org.get("Name") or ""),
            period_lock_date=parse_xero_date(org.get("PeriodLockDate")),
            end_of_year_lock_date=parse_xero_date(org.get("EndOfYearLockDate")),
            is_demo_company=bool(org.get("IsDemoCompany", False)),
        )

    async def list_resource(
        self,
        *,
        access_token: str,
        tenant_id: str,
        resource: SyncResource,
        modified_since: str | None,
        page: int,
        tracker: RateLimitTracker,
        tier: XeroTier,
    ) -> PagedResult:
        path = resource_path(resource)
        params: dict[str, Any] = {"page": page, "pageSize": MAX_PAGE_SIZE}
        if resource is SyncResource.BILLS:
            params["where"] = 'Type=="ACCPAY"'
        elif resource is SyncResource.INVOICES:
            # Both sides sync through the same endpoint; the service splits
            # ACCREC (invoices) from ACCPAY (bills) when storing snapshots.
            params["where"] = 'Type=="ACCREC"'
        headers = {
            "Authorization": f"Bearer {access_token}",
            "xero-tenant-id": tenant_id,
            "Accept": "application/json",
        }
        if modified_since:
            headers["If-Modified-Since"] = modified_since
        payload = await self._get_with_limits(
            f"{API_BASE_URL}{path}",
            access_token=access_token,
            tenant_id=tenant_id,
            params=params,
            headers=headers,
            tracker=tracker,
            tier=tier,
        )
        key = path.rsplit("/", 1)[-1]
        items = payload.get(key, [])
        return PagedResult(
            items=list(items) if isinstance(items, list) else [],
            page=page,
            page_size=MAX_PAGE_SIZE,
        )

    async def get_trial_balance(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker, tier: XeroTier
    ) -> dict[str, Any]:
        return await self._get_with_limits(
            f"{API_BASE_URL}/Reports/TrialBalance",
            access_token=access_token,
            tenant_id=tenant_id,
            params={},
            headers={
                "Authorization": f"Bearer {access_token}",
                "xero-tenant-id": tenant_id,
                "Accept": "application/json",
            },
            tracker=tracker,
            tier=tier,
        )

    async def _get_with_limits(
        self,
        url: str,
        *,
        access_token: str,
        tenant_id: str,
        params: dict[str, Any],
        headers: dict[str, str],
        tracker: RateLimitTracker,
        tier: XeroTier,
    ) -> dict[str, Any]:
        """``_get_with_limits_inner`` behind the Xero circuit breaker."""
        return await self._breaker.call(
            lambda: self._get_with_limits_inner(
                url,
                access_token=access_token,
                tenant_id=tenant_id,
                params=params,
                headers=headers,
                tracker=tracker,
                tier=tier,
            )
        )

    async def _get_with_limits_inner(
        self,
        url: str,
        *,
        access_token: str,
        tenant_id: str,
        params: dict[str, Any],
        headers: dict[str, str],
        tracker: RateLimitTracker,
        tier: XeroTier,
    ) -> dict[str, Any]:
        """One rate-limited GET: waits for the per-minute window when it is
        full, retries a 429 up to 3 times honouring ``Retry-After``, and
        reconciles the daily count from ``X-DayLimit-Remaining``. A day-budget
        overrun raises instead of waiting until tomorrow."""
        self._require_configured()
        client = await self._client()
        for attempt in range(MAX_429_RETRIES + 1):
            now = datetime.now(UTC)
            if tracker.remaining_today(now, tier) <= 0:
                raise XeroRateLimitedError(
                    "Xero daily call budget for this organisation is exhausted "
                    "(1,000/day on Starter, 5,000/day on higher plans). "
                    "The sync resumes when the budget resets.",
                    retry_after_seconds=3600,
                )
            wait = tracker.seconds_until_minute_reset(now)
            if wait > 0:
                await self._sleep(wait)
            async with self._semaphore:
                try:
                    response = await client.get(url, params=params, headers=headers)
                except httpx.HTTPError as exc:
                    raise XeroUnavailableError(
                        f"Xero request could not reach {url}: {exc}"
                    ) from exc
            tracker.record_call(datetime.now(UTC))
            day_remaining = response.headers.get("X-DayLimit-Remaining")
            if day_remaining is not None:
                try:
                    tracker.apply_day_limit_remaining(
                        datetime.now(UTC),
                        tier=tier,
                        day_limit_remaining=int(day_remaining),
                    )
                except ValueError:
                    pass
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                parsed: int | None = None
                if retry_after is not None:
                    try:
                        parsed = int(retry_after)
                    except ValueError:
                        parsed = None
                if attempt >= MAX_429_RETRIES:
                    raise XeroRateLimitedError(
                        "Xero rate limit (429) persisted after retries.",
                        retry_after_seconds=parsed,
                    )
                await self._sleep(retry_delay_seconds(attempt=attempt, retry_after=parsed))
                continue
            if response.status_code >= 500:
                raise XeroUnavailableError(
                    f"Xero request to {url} failed with HTTP {response.status_code}."
                )
            if response.status_code != 200:
                raise XeroApiError(
                    f"Xero request to {url} failed with HTTP {response.status_code}."
                )
            return response.json()  # type: ignore[no-any-return]
        raise XeroApiError(f"Xero request to {url} failed after retries.")
