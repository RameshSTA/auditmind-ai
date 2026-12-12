"""Xero Sync exceptions, built on the shared RFC 7807 error hierarchy.

Lives in the application layer, not domain — the domain layer stays
framework-free; ``shared.errors`` imports FastAPI, so anything built on it
belongs at or above the application layer.
"""

from __future__ import annotations

from fastapi import status

from auditmind_api.shared.errors import AuditMindError


class XeroNotConfiguredError(AuditMindError):
    """The deployment supplied no Xero OAuth2 credentials. A 503, not a 500:
    the deployment is missing configuration, not the code failing — and the
    message names the env vars to set. The connector refuses cleanly; it
    never pretends to sync."""

    type_slug = "xero-not-configured"
    title = "Xero is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class XeroTokenCipherMissingError(AuditMindError):
    """No Fernet key is configured for the token store. A 503: connecting
    would store tokens in the clear, so the flow refuses before any token
    exists — the same fail-closed rule as TOTP enrolment."""

    type_slug = "xero-token-cipher-missing"
    title = "Xero token encryption is not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class XeroNotConnectedError(AuditMindError):
    """A sync was requested with no stored access token. A 409: Xero is
    configured, but the connect flow has not produced a persisted token."""

    type_slug = "xero-not-connected"
    title = "Xero is not connected"
    status_code = status.HTTP_409_CONFLICT


class XeroNeedsReconnectError(AuditMindError):
    """The refresh token is dead (e.g. the 60-day refresh token lapsed) and
    the stored tokens have been discarded. A 409: only a human reconnect can
    fix this — no retry will revive a lapsed refresh token."""

    type_slug = "xero-needs-reconnect"
    title = "Xero needs reconnecting"
    status_code = status.HTTP_409_CONFLICT


class XeroApiError(AuditMindError):
    """Xero's API answered with an error (or could not be reached). A 502:
    the failure is upstream, and the detail carries Xero's status, not a
    stack trace."""

    type_slug = "xero-api-error"
    title = "Xero request failed"
    status_code = status.HTTP_502_BAD_GATEWAY


class XeroUnavailableError(XeroApiError):
    """Xero could not be reached or answered 5xx. The only Xero failure that counts towards the
    circuit breaker: a 4xx or a 429 means Xero is up and answering."""


class XeroRateLimitedError(AuditMindError):
    """The organisation's Xero budget is exhausted (daily cap) or the
    per-minute window would not clear after retries. A 429 with
    ``Retry-After``: the sync stops honestly instead of hammering Xero."""

    type_slug = "xero-rate-limited"
    title = "Xero rate limit reached"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, detail: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class XeroBridgeNotWiredError(AuditMindError):
    """A Risk bridge the service needs (transaction import, rule scan, or
    anomaly read) was not wired. A 503: the application factory
    (``main.py``) wires these through the composition root — a service built
    by the context's own dependency factory has no bridges, by design, so a
    sync attempted outside the wired app fails closed with this message
    instead of silently skipping the monitoring step."""

    type_slug = "xero-bridge-not-wired"
    title = "Xero monitoring bridge is not wired"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class XeroWebhookError(AuditMindError):
    """A webhook delivery failed verification (bad signature, unknown tenant,
    or no webhook key configured). A 401: Xero will retry, and the rejection
    is logged, not silently accepted."""

    type_slug = "xero-webhook-error"
    title = "Xero webhook could not be verified"
    status_code = status.HTTP_401_UNAUTHORIZED
