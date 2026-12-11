"""MYOB Business API client — AccountRight / MYOB Business files, read-only.

Real calls against the documented endpoints (developer.myob.com,
apisupport.myob.com), no live call ever made from this codebase without
credentials (none exist here):

- Authorisation: ``GET https://secure.myob.com/oauth2/account/authorize``
  (PKCE S256; ``prompt=consent`` is required for the company-file GUID
  (``businessId``) to be returned in the redirect).
- Token exchange: ``POST https://secure.myob.com/oauth2/v1/authorize``
  (``client_id``, ``client_secret``, ``grant_type=authorization_code``,
  ``code``, ``redirect_uri`` as request parameters).
- Data: ``GET https://api.myob.com/accountright/{businessId}/...`` —
  ``/Contact/Customer``, ``/Contact/Supplier``, ``/Sale/Invoice``,
  ``/Purchase/Bill``, ``/GeneralLedger/Account``,
  ``/Banking/SpendMoneyTxn``, ``/Banking/ReceiveMoneyTxn``,
  ``/GeneralLedger/TrialBalance``. Pagination is OData ``$top`` / ``$skip``;
  incremental filter is ``$filter=LastModified gt datetime'...'``.
- Every data call also sends ``x-myobapi-key: <client_id>`` and
  ``x-myobapi-version: v2`` headers.

Limits (MYOB's own API error documentation and community support threads,
read 3 Dec 2026): default 8 API calls per second per API key, 1,000,000
calls per day per API key. The rate-limit signal is HTTP **403** with a
``RateLimitError`` ("API key has exceeded the per-second rate limit" /
"...daily rate limit") — NOT 429. This client treats that 403 as
rate-limited and backs off; a 429 is honoured the same way if MYOB ever
returns one.

Deliberately absent — enforced by ``_ALLOWED_PATH_PREFIXES`` /
``_check_allowed`` before any HTTP is made: ``/GeneralLedger/
JournalTransaction`` (journals are the raw ledger — the trial-balance
proof is the balance check, same policy as Xero's Journals rule) and every
POST/PUT/DELETE. This client has no write method at all.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from auditmind_api.accounting_sync.application.exceptions import (
    AccountingApiError,
    AccountingNotConfiguredError,
    AccountingRateLimitedError,
    AccountingUnavailableError,
)
from auditmind_api.accounting_sync.domain.entities import Provider, SyncResource
from auditmind_api.accounting_sync.domain.ports import PagedResult, TokenResponse
from auditmind_api.accounting_sync.domain.rate_limits import (
    MAX_429_RETRIES,
    MYOB_ACCESS_TOKEN_TTL_SECONDS_FALLBACK,
    MYOB_MAX_PAGE_SIZE,
    RateLimitTracker,
    retry_delay_seconds,
)
from auditmind_api.accounting_sync.domain.sync import (
    MYOB_API_BASE_URL,
    MYOB_AUTHORIZE_URL,
    MYOB_PATHS,
    MYOB_SCOPES,
    MYOB_TOKEN_URL,
)
from auditmind_api.shared.resilience import CircuitBreaker, RetryPolicy, retry_async

#: Read paths this client is ever allowed to GET (relative to the company
#: file base). ``/GeneralLedger/JournalTransaction`` is deliberately absent
#: (see the module docstring).
_ALLOWED_PATH_PREFIXES: frozenset[str] = frozenset(
    {
        "/Contact/Customer",
        "/Contact/Supplier",
        "/Sale/Invoice",
        "/Purchase/Bill",
        "/GeneralLedger/Account",
        "/Banking/SpendMoneyTxn",
        "/Banking/ReceiveMoneyTxn",
        "/GeneralLedger/TrialBalance",
    }
)

SleepFn = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class MyobClientConfig:
    client_id: str
    client_secret: str
    redirect_uri: str

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)


# One breaker for every MYOB call in this process: 5 consecutive "MYOB is down" failures
# open it for 30 s, so an outage fails fast (503 + Retry-After) instead of tying up sync workers.
myob_breaker = CircuitBreaker(
    "myob",
    failure_threshold=5,
    recovery_timeout_seconds=30.0,
    is_failure=lambda exc: isinstance(exc, AccountingUnavailableError),
)
_RETRY = RetryPolicy(max_attempts=3, base_delay_seconds=0.5, max_delay_seconds=5.0)


class HttpxMyobApiClient:
    """Config-gated MYOB client. ``http_client`` is injectable so tests drive
    every call through httpx's ``MockTransport`` without touching the
    network; ``sleep`` is injectable so throttle/backoff tests never wait."""

    provider = Provider.MYOB

    def __init__(
        self,
        config: MyobClientConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: SleepFn | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._config = config
        self._breaker = breaker or myob_breaker
        self._http_client = http_client
        self._sleep = sleep or asyncio.sleep
        self._semaphore = asyncio.Semaphore(8)

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    def _require_configured(self) -> None:
        if not self._config.is_configured:
            raise AccountingNotConfiguredError(
                "MYOB is not configured: set AUDITMIND_MYOB_CLIENT_ID, "
                "AUDITMIND_MYOB_CLIENT_SECRET and AUDITMIND_MYOB_REDIRECT_URI "
                "(or the matching Key Vault secrets). CSV/Excel import is the "
                "working ingestion path until then."
            )

    @staticmethod
    def check_allowed_path(path: str) -> None:
        """Refuses a disallowed path before any HTTP is made — the
        Journals-equivalent guard. ``/GeneralLedger/JournalTransaction``
        raises here, so no code path can ever read the raw ledger."""
        if not any(
            path == prefix or path.startswith(prefix + "/") for prefix in _ALLOWED_PATH_PREFIXES
        ):
            raise AccountingApiError(
                f"MYOB path {path!r} is not on this sync's allowlist "
                "(read-only sync: contacts, invoices, bills, accounts, "
                "spend/receive-money transactions, and the trial balance "
                "only — JournalTransaction is never called)."
            )

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        """The OAuth2 authorisation URL to redirect the user to.
        ``prompt=consent`` is required for MYOB to return the company-file
        GUID (``businessId``) in the redirect."""
        self._require_configured()
        query = urlencode(
            {
                "client_id": self._config.client_id,
                "redirect_uri": self._config.redirect_uri,
                "response_type": "code",
                "scope": " ".join(MYOB_SCOPES),
                "prompt": "consent",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{MYOB_AUTHORIZE_URL}?{query}"

    async def _client(self) -> httpx.AsyncClient:
        return self._http_client or httpx.AsyncClient(timeout=30.0)

    def _headers(self, access_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access_token}",
            "x-myobapi-key": self._config.client_id,
            "x-myobapi-version": "v2",
            "Accept": "application/json",
        }

    async def _post_token(self, params: dict[str, str]) -> TokenResponse:
        self._require_configured()
        client = await self._client()
        try:
            response = await client.post(MYOB_TOKEN_URL, params=params)
        except httpx.HTTPError as exc:
            raise AccountingApiError(
                f"MYOB token request could not reach {MYOB_TOKEN_URL}: {exc}"
            ) from exc
        if response.status_code != 200:
            raise AccountingApiError(f"MYOB token request failed with HTTP {response.status_code}.")
        payload = response.json()
        return TokenResponse(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]),
            expires_in_seconds=int(
                payload.get("expires_in", MYOB_ACCESS_TOKEN_TTL_SECONDS_FALLBACK)
            ),
            # MYOB does not document a refresh-token expiry in the token
            # response: the service stores None (unknown) and only treats a
            # refresh as dead when MYOB rejects it with invalid_grant.
            refresh_expires_in_seconds=None,
            scope=str(payload.get("scope", "")),
        )

    async def exchange_code(self, *, code: str, code_verifier: str) -> TokenResponse:
        # MYOB's token endpoint takes the parameters as request parameters
        # (not a form body, not Basic auth). PKCE is supported by MYOB's
        # OAuth2 server; the verifier is sent as ``code_verifier``.
        return await self._post_token(
            {
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._config.redirect_uri,
                "code_verifier": code_verifier,
            }
        )

    async def refresh_access_token(self, *, refresh_token: str) -> TokenResponse:
        return await self._post_token(
            {
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            }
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
    ) -> PagedResult:
        """Lists one page of one resource. Resources needing two calls
        (contacts: Customer+Supplier; bank transactions: SpendMoney+
        ReceiveMoney) query each path at the same ``$skip`` and concatenate
        — one page of the resource is one page of each of its paths."""
        self._require_configured()
        paths = MYOB_PATHS[resource]
        skip = (page - 1) * MYOB_MAX_PAGE_SIZE
        items: list[dict[str, Any]] = []
        full_page = False
        for path in paths:
            self.check_allowed_path(path)
            params: dict[str, Any] = {
                "$top": MYOB_MAX_PAGE_SIZE,
                "$skip": skip,
            }
            if modified_since:
                params["$filter"] = f"LastModified gt datetime'{modified_since}'"
            payload = await self._get_with_limits(
                f"{MYOB_API_BASE_URL}/{tenant_id}{path}",
                access_token=access_token,
                params=params,
                tracker=tracker,
            )
            page_items = payload.get("Items", []) if isinstance(payload, dict) else []
            if isinstance(page_items, list):
                items.extend(page_items)
                if len(page_items) >= MYOB_MAX_PAGE_SIZE:
                    full_page = True
        # PagedResult.has_more is len(items) >= page_size: a full page on
        # any path means there may be more.
        return PagedResult(
            items=items,
            page=page,
            page_size=len(items) if full_page else len(items) + 1,
        )

    async def get_trial_balance(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker
    ) -> dict[str, Any] | list[dict[str, Any]]:
        path = "/GeneralLedger/TrialBalance"
        self.check_allowed_path(path)
        try:
            return await self._get_with_limits(
                f"{MYOB_API_BASE_URL}/{tenant_id}{path}",
                access_token=access_token,
                params={},
                tracker=tracker,
            )
        except AccountingApiError as exc:
            # A company file without the trial-balance endpoint answers 404:
            # the sync records the trial balance as unknown (balanced: null),
            # never as balanced — so surface the 404 as an empty report
            # rather than failing the whole run. Any other failure still raises.
            if "HTTP 404" in str(exc):
                return {}
            raise

    @staticmethod
    def _is_rate_limited(response: httpx.Response) -> bool:
        """MYOB signals rate limiting with HTTP 403 + a RateLimitError body
        (per MYOB's own error documentation) — not 429. A 429 is honoured
        the same way if MYOB ever returns one."""
        if response.status_code == 429:
            return True
        if response.status_code != 403:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        if isinstance(payload, dict):
            return "RateLimitError" in str(payload.get("Name", "")) or (
                "rate limit" in str(payload.get("Message", "")).lower()
            )
        return False

    async def _get_with_limits(
        self,
        url: str,
        *,
        access_token: str,
        params: dict[str, Any],
        tracker: RateLimitTracker,
    ) -> dict[str, Any]:
        """``_get_with_limits_inner`` behind retry (provider down) and the circuit breaker."""
        return await retry_async(
            lambda: self._breaker.call(
                lambda: self._get_with_limits_inner(
                    url,
                    access_token=access_token,
                    params=params,
                    tracker=tracker,
                )
            ),
            policy=_RETRY,
            retry_on=(AccountingUnavailableError,),
            sleep=self._sleep,
        )

    async def _get_with_limits_inner(
        self,
        url: str,
        *,
        access_token: str,
        params: dict[str, Any],
        tracker: RateLimitTracker,
    ) -> dict[str, Any]:
        """One rate-limited GET: waits for the per-second window when it is
        full (8/s per API key), retries a throttle response (403
        RateLimitError, or 429) up to 3 times honouring ``Retry-After``."""
        self._require_configured()
        client = await self._client()
        for attempt in range(MAX_429_RETRIES + 1):
            now = datetime.now(UTC)
            wait = tracker.seconds_until_second_reset(now)
            if wait > 0:
                await self._sleep(wait)
            remaining = tracker.remaining_today(now)
            if remaining is not None and remaining <= 0:
                raise AccountingRateLimitedError(
                    "MYOB daily call budget for this API key is exhausted "
                    "(1,000,000/day). The sync resumes when the budget resets.",
                    retry_after_seconds=3600,
                )
            async with self._semaphore:
                try:
                    response = await client.get(
                        url, params=params, headers=self._headers(access_token)
                    )
                except httpx.HTTPError as exc:
                    raise AccountingUnavailableError(
                        f"MYOB request could not reach {url}: {exc}"
                    ) from exc
            tracker.record_call(datetime.now(UTC))
            if self._is_rate_limited(response):
                retry_after = response.headers.get("Retry-After")
                parsed: int | None = None
                if retry_after is not None:
                    try:
                        parsed = int(retry_after)
                    except ValueError:
                        parsed = None
                if attempt >= MAX_429_RETRIES:
                    raise AccountingRateLimitedError(
                        "MYOB rate limit persisted after retries.",
                        retry_after_seconds=parsed,
                    )
                await self._sleep(retry_delay_seconds(attempt=attempt, retry_after=parsed))
                continue
            if response.status_code >= 500:
                raise AccountingUnavailableError(
                    f"MYOB request to {url} failed with " f"HTTP {response.status_code}."
                )
            if response.status_code != 200:
                raise AccountingApiError(
                    f"MYOB request to {url} failed with " f"HTTP {response.status_code}."
                )
            payload = response.json()
            return payload if isinstance(payload, dict) else {"Items": payload}
        raise AccountingApiError(f"MYOB request to {url} failed after retries.")
