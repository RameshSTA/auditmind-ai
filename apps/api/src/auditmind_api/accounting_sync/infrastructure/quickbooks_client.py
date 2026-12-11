"""QuickBooks Online HTTP client — v3 Accounting API, read-only.

Real calls against the documented endpoints (developer.intuit.com), no live
call ever made from this codebase without credentials (none exist here):

- Authorisation: ``GET https://appcenter.intuit.com/connect/oauth2``
  (PKCE S256: ``code_challenge`` + ``code_challenge_method=S256``).
- Token exchange / refresh: ``POST
  https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer`` (client
  credentials via HTTP Basic auth; refresh rotates both tokens).
- Data: ``GET https://quickbooks.api.intuit.com/v3/company/{realmId}/query``
  (``SELECT * FROM <Entity> WHERE MetaData.LastUpdatedTime > '...'``,
  ``STARTPOSITION`` / ``MAXRESULTS`` up to 1,000) and ``GET
  .../reports/TrialBalance``. Sandbox base is
  ``https://sandbox-quickbooks.api.intuit.com/v3/company/{realmId}``.
- Every data call sends ``Accept: application/json`` and
  ``minorversion=75``.

Limits (Intuit's "API call limits and throttling" article, read 3 Dec 2026):
500/min/realm, 10 concurrent/sec/realm+app, 40 batch/min, max 30 payloads
per batch; a throttled request returns HTTP 429 and Intuit's instruction is
to wait 60 seconds before retrying. The client enforces the per-second and
per-minute budgets by waiting for the window to roll over and retries a 429
up to 3 times honouring ``Retry-After``.

Deliberately absent — enforced by ``_ALLOWED_ENTITIES`` / ``_check_allowed``
before any HTTP is made, so a programming error fails here, not at Intuit:
any ``JournalEntry`` query (journals are the raw ledger — the
trial-balance proof is the balance check, same policy as Xero's Journals
rule), the ``/batch`` endpoint, and every POST/PUT/DELETE. This client has
no write method at all.
"""

from __future__ import annotations

import asyncio
import base64
import re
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
    QB_ACCESS_TOKEN_TTL_SECONDS,
    QB_MAX_QUERY_RESULTS,
    QB_THROTTLE_WAIT_SECONDS,
    RateLimitTracker,
    retry_delay_seconds,
)
from auditmind_api.accounting_sync.domain.sync import (
    QB_API_BASE_URL,
    QB_AUTHORIZE_URL,
    QB_ENTITIES,
    QB_MINOR_VERSION,
    QB_SANDBOX_BASE_URL,
    QB_SCOPES,
)
from auditmind_api.shared.resilience import CircuitBreaker, RetryPolicy, retry_async

#: Entities this client is ever allowed to query. ``JournalEntry`` is
#: deliberately absent (see the module docstring); ``Batch`` is absent
#: because this client never writes.
_ALLOWED_ENTITIES: frozenset[str] = frozenset(
    {"Customer", "Vendor", "Invoice", "Bill", "Account", "Purchase", "Deposit"}
)

#: Paths (relative to the company base) this client is ever allowed to GET.
_ALLOWED_REPORTS: frozenset[str] = frozenset({"TrialBalance"})

SleepFn = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class QuickBooksClientConfig:
    client_id: str
    client_secret: str
    redirect_uri: str
    use_sandbox: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    @property
    def base_url(self) -> str:
        return QB_SANDBOX_BASE_URL if self.use_sandbox else QB_API_BASE_URL


_ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}(T[\d:.]+(Z|[+-]\d{2}:\d{2})?)?")

# One breaker for every QuickBooks call in this process: 5 consecutive "QuickBooks is down" failures
# open it for 30 s, so an outage fails fast (503 + Retry-After) instead of tying up sync workers.
quickbooks_breaker = CircuitBreaker(
    "quickbooks",
    failure_threshold=5,
    recovery_timeout_seconds=30.0,
    is_failure=lambda exc: isinstance(exc, AccountingUnavailableError),
)
_RETRY = RetryPolicy(max_attempts=3, base_delay_seconds=0.5, max_delay_seconds=5.0)


class HttpxQuickBooksApiClient:
    """Config-gated QuickBooks client. ``http_client`` is injectable so tests
    drive every call through httpx's ``MockTransport`` without touching the
    network; ``sleep`` is injectable so 429/backoff tests never wait."""

    provider = Provider.QUICKBOOKS

    def __init__(
        self,
        config: QuickBooksClientConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: SleepFn | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._config = config
        self._breaker = breaker or quickbooks_breaker
        self._http_client = http_client
        self._sleep = sleep or asyncio.sleep
        self._semaphore = asyncio.Semaphore(10)

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    def _require_configured(self) -> None:
        if not self._config.is_configured:
            raise AccountingNotConfiguredError(
                "QuickBooks is not configured: set AUDITMIND_QUICKBOOKS_CLIENT_ID, "
                "AUDITMIND_QUICKBOOKS_CLIENT_SECRET and "
                "AUDITMIND_QUICKBOOKS_REDIRECT_URI (or the matching Key Vault "
                "secrets). CSV/Excel import is the working ingestion path until then."
            )

    @staticmethod
    def check_allowed_entity(entity: str) -> None:
        """Refuses a disallowed entity before any HTTP is made — the
        Journals-equivalent guard. ``JournalEntry`` raises here, so no code
        path can ever query the raw ledger."""
        if entity not in _ALLOWED_ENTITIES:
            raise AccountingApiError(
                f"QuickBooks entity {entity!r} is not on this sync's allowlist "
                "(read-only sync: Customer, Vendor, Invoice, Bill, Account, "
                "Purchase, Deposit, and the TrialBalance report only — "
                "JournalEntry and batch are never called)."
            )

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        """The OAuth2 authorisation URL to redirect the user to (PKCE S256).
        Pure URL building — refuses when credentials are absent entirely."""
        self._require_configured()
        query = urlencode(
            {
                "client_id": self._config.client_id,
                "scope": " ".join(QB_SCOPES),
                "redirect_uri": self._config.redirect_uri,
                "response_type": "code",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{QB_AUTHORIZE_URL}?{query}"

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
                "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
                data=data,
                headers={
                    "Authorization": self._basic_auth(),
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise AccountingApiError(
                "QuickBooks token request could not reach the token endpoint: " f"{exc}"
            ) from exc
        if response.status_code != 200:
            raise AccountingApiError(
                "QuickBooks token request failed with " f"HTTP {response.status_code}."
            )
        payload = response.json()
        refresh_expires = payload.get("x_refresh_token_expires_in")
        return TokenResponse(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]),
            expires_in_seconds=int(payload.get("expires_in", QB_ACCESS_TOKEN_TTL_SECONDS)),
            refresh_expires_in_seconds=(
                int(refresh_expires) if refresh_expires is not None else None
            ),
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

    @staticmethod
    def build_query(*, entity: str, modified_since: str | None, start_position: int) -> str:
        """Builds the Intuit query-language SELECT for one entity page.
        Raises for a disallowed entity before any HTTP is made."""
        HttpxQuickBooksApiClient.check_allowed_entity(entity)
        if modified_since and not _ISO_TIMESTAMP.fullmatch(modified_since):
            # Interpolated into the query string below, so it must be a plain timestamp.
            raise AccountingApiError("QuickBooks modified_since must be an ISO-8601 timestamp.")
        where = f" WHERE MetaData.LastUpdatedTime > '{modified_since}'" if modified_since else ""
        return (
            f"SELECT * FROM {entity}{where} "  # noqa: S608
            f"STARTPOSITION {start_position} MAXRESULTS {QB_MAX_QUERY_RESULTS}"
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
        """Lists one page of one resource. Resources needing two entities
        (contacts: Customer+Vendor; bank transactions: Purchase+Deposit)
        query each entity at the same start position and concatenate — one
        page of the resource is one page of each of its entities."""
        self._require_configured()
        entities = QB_ENTITIES[resource]
        start_position = (page - 1) * QB_MAX_QUERY_RESULTS + 1
        items: list[dict[str, Any]] = []
        full_page = False
        for entity in entities:
            result = await self._query_entity(
                access_token=access_token,
                tenant_id=tenant_id,
                entity=entity,
                modified_since=modified_since,
                start_position=start_position,
                tracker=tracker,
            )
            items.extend(result.items)
            if len(result.items) >= QB_MAX_QUERY_RESULTS:
                full_page = True
        # PagedResult.has_more is len(items) >= page_size: a full page on
        # any entity means there may be more, so page_size stays at the
        # item count (has_more True); otherwise it is one above it (False).
        return PagedResult(
            items=items,
            page=page,
            page_size=len(items) if full_page else len(items) + 1,
        )

    async def _query_entity(
        self,
        *,
        access_token: str,
        tenant_id: str,
        entity: str,
        modified_since: str | None,
        start_position: int,
        tracker: RateLimitTracker,
    ) -> PagedResult:
        self.check_allowed_entity(entity)
        query = self.build_query(
            entity=entity,
            modified_since=modified_since,
            start_position=start_position,
        )
        payload = await self._get_with_limits(
            f"{self._config.base_url}/{tenant_id}/query",
            access_token=access_token,
            params={"query": query, "minorversion": QB_MINOR_VERSION},
            tracker=tracker,
        )
        query_response = payload.get("QueryResponse") or {}
        items = query_response.get(entity, [])
        return PagedResult(
            items=list(items) if isinstance(items, list) else [],
            page=(start_position - 1) // QB_MAX_QUERY_RESULTS + 1,
            page_size=QB_MAX_QUERY_RESULTS,
        )

    async def get_trial_balance(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker
    ) -> dict[str, Any]:
        return await self._get_with_limits(
            f"{self._config.base_url}/{tenant_id}/reports/TrialBalance",
            access_token=access_token,
            params={"minorversion": QB_MINOR_VERSION},
            tracker=tracker,
            is_report=True,
        )

    async def _get_with_limits(
        self,
        url: str,
        *,
        access_token: str,
        params: dict[str, Any],
        tracker: RateLimitTracker,
        is_report: bool = False,
    ) -> dict[str, Any]:
        """``_get_with_limits_inner`` behind retry (provider down) and the circuit breaker."""
        return await retry_async(
            lambda: self._breaker.call(
                lambda: self._get_with_limits_inner(
                    url,
                    access_token=access_token,
                    params=params,
                    tracker=tracker,
                    is_report=is_report,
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
        is_report: bool = False,
    ) -> dict[str, Any]:
        """One rate-limited GET: waits for the per-second window when it is
        full, retries a 429 up to 3 times honouring ``Retry-After`` (Intuit's
        instruction is to wait 60 seconds before retrying — a ``Retry-After``
        of 60 is honoured as-is)."""
        self._require_configured()
        client = await self._client()
        for attempt in range(MAX_429_RETRIES + 1):
            now = datetime.now(UTC)
            wait = tracker.seconds_until_second_reset(now)
            if wait > 0:
                await self._sleep(wait)
            wait = tracker.seconds_until_minute_reset(now)
            if wait > 0:
                await self._sleep(wait)
            async with self._semaphore:
                try:
                    response = await client.get(
                        url,
                        params=params,
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/json",
                        },
                    )
                except httpx.HTTPError as exc:
                    raise AccountingUnavailableError(
                        f"QuickBooks request could not reach {url}: {exc}"
                    ) from exc
            tracker.record_call(datetime.now(UTC), is_report=is_report)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                parsed: int | None = None
                if retry_after is not None:
                    try:
                        parsed = int(retry_after)
                    except ValueError:
                        parsed = None
                if attempt >= MAX_429_RETRIES:
                    raise AccountingRateLimitedError(
                        "QuickBooks rate limit (429) persisted after retries. "
                        "Intuit's instruction is to wait 60 seconds before "
                        "retrying.",
                        retry_after_seconds=parsed or QB_THROTTLE_WAIT_SECONDS,
                    )
                await self._sleep(retry_delay_seconds(attempt=attempt, retry_after=parsed))
                continue
            if response.status_code >= 500:
                raise AccountingUnavailableError(
                    f"QuickBooks request to {url} failed with " f"HTTP {response.status_code}."
                )
            if response.status_code != 200:
                raise AccountingApiError(
                    f"QuickBooks request to {url} failed with " f"HTTP {response.status_code}."
                )
            return response.json()  # type: ignore[no-any-return]
        raise AccountingApiError(f"QuickBooks request to {url} failed after retries.")
