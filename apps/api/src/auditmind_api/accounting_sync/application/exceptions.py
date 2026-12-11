"""Accounting Sync exceptions, built on the shared RFC 7807 error hierarchy.

Lives in the application layer, not domain — the domain layer stays
framework-free; ``shared.errors`` imports FastAPI, so anything built on it
belongs at or above the application layer.
"""

from __future__ import annotations

from fastapi import status

from auditmind_api.shared.errors import AuditMindError


class AccountingNotConfiguredError(AuditMindError):
    """The deployment supplied no OAuth2 credentials for the provider. A 503,
    not a 500: the deployment is missing configuration, not the code failing
    — and the message names the env vars to set. The connector refuses
    cleanly; it never pretends to sync."""

    type_slug = "accounting-not-configured"
    title = "Accounting provider is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class AccountingTokenCipherMissingError(AuditMindError):
    """No Fernet key is configured for the token store. A 503: connecting
    would store tokens in the clear, so the flow refuses before any token
    exists — the same fail-closed rule as TOTP enrolment."""

    type_slug = "accounting-token-cipher-missing"
    title = "Accounting token encryption is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class AccountingNotConnectedError(AuditMindError):
    """A sync was requested with no stored access token. A 409: the provider
    is configured, but the connect flow has not produced a persisted token."""

    type_slug = "accounting-not-connected"
    title = "Accounting provider is not connected"
    status_code = status.HTTP_409_CONFLICT


class AccountingNeedsReconnectError(AuditMindError):
    """The refresh token is dead and the stored tokens have been discarded.
    A 409: only a human reconnect can fix this — no retry will revive a
    lapsed refresh token."""

    type_slug = "accounting-needs-reconnect"
    title = "Accounting provider needs reconnecting"
    status_code = status.HTTP_409_CONFLICT


class AccountingApiError(AuditMindError):
    """The provider's API answered with an error (or could not be reached).
    A 502: the failure is upstream, and the detail carries the provider's
    status, not a stack trace."""

    type_slug = "accounting-api-error"
    title = "Accounting provider request failed"
    status_code = status.HTTP_502_BAD_GATEWAY


class AccountingUnavailableError(AccountingApiError):
    """The provider is down or unreachable (network error or HTTP 5xx), as opposed to rejecting
    one request. Retried with backoff, and counted by the provider's circuit breaker."""

    type_slug = "accounting-provider-unavailable"
    title = "Accounting provider unavailable"


class AccountingRateLimitedError(AuditMindError):
    """The provider's budget is exhausted or the throttle would not clear
    after retries. A 429 with ``Retry-After``: the sync stops honestly
    instead of hammering the provider."""

    type_slug = "accounting-rate-limited"
    title = "Accounting provider rate limit reached"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, detail: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class AccountingBridgeNotWiredError(AuditMindError):
    """A Risk bridge the service needs (transaction import, rule scan, or
    anomaly read) was not wired. A 503: the application factory
    (``main.py``) wires these through the composition root — a service built
    by the context's own dependency factory has no bridges, by design, so a
    sync attempted outside the wired app fails closed with this message
    instead of silently skipping the monitoring step."""

    type_slug = "accounting-bridge-not-wired"
    title = "Accounting monitoring bridge is not wired"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
