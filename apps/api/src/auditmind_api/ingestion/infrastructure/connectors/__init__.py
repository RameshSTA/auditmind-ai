"""Accounting connectors (Xero + MYOB) — Phase 1, item 9.

Honest status, stated up front: **live sync is NOT wired**. No Xero/MYOB
OAuth credentials exist in this repo, no sandbox account is available here,
and no access token is persisted anywhere in this codebase. What *is*
implemented, for real:

- the documented API surface for both providers (endpoints, OAuth2 flow,
  scopes) — verified against the providers' public docs (see each module),
- a config-gated client that refuses cleanly (``ConnectorNotConfiguredError``,
  HTTP 503) when credentials are absent,
- a real OAuth2 authorisation-URL builder and a real token-exchange call
  (httpx, injectable transport for tests) — the flow works the moment
  credentials are supplied; it simply has never run against a live provider
  from here,
- pure mapping functions from provider payloads to the transaction-record
  shape ``RiskService.import_transactions`` accepts, so a future sync step
  is a call, not a redesign.

What is NOT implemented (and must not be claimed): token persistence /
refresh (there is no token store yet — the callback exchanges the code and
returns only a status, never the token), tenant/company-file selection
persistence, scheduled sync, or any live data call. CSV/Excel import is the
working ingestion path until those exist.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AccountingConnectorConfig:
    """OAuth2 client credentials for one provider, from ``Settings``.

    All three fields must be non-empty for the provider to count as
    configured. The secret arrives via environment or Key Vault (see
    ``shared/settings.py``) — it is never logged, never returned in any
    response, and never written to the database."""

    client_id: str
    client_secret: str
    redirect_uri: str

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)
