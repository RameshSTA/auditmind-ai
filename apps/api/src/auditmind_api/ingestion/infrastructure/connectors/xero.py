"""Xero connector — Accounting API (read-only AP scope).

API surface (Xero Developer docs, developer.xero.com, verified 3 Dec 2026):

- Authorisation: ``GET https://login.xero.com/identity/connect/authorize``
  (``client_id``, ``redirect_uri``, ``response_type=code``, ``scope``,
  ``state``).
- Token exchange / refresh: ``POST https://identity.xero.com/connect/token``
  (``grant_type=authorization_code``, ``code``, ``redirect_uri``; client
  credentials via HTTP Basic auth).
- Tenants: ``GET https://api.xero.com/connections`` (Bearer token) lists the
  organisations the token can access; every Accounting API call then carries
  the tenant id in the ``xero-tenant-id`` header.
- Invoices: ``GET https://api.xero.com/api.xro/2.0/Invoices`` — filter
  ``where=Type=="ACCPAY"`` for supplier invoices. Response invoices carry
  ``InvoiceNumber``, ``Contact.Name``, ``Date`` as a Microsoft JSON date
  (``/Date(1704067200000)/`` — milliseconds since epoch), ``Total``,
  ``CurrencyCode``, ``Status``, ``Type``.
- Scopes requested (read-only, least privilege for AP): ``offline_access
  openid profile email accounting.transactions.read accounting.contacts.read``.

Nothing here is faked: every HTTP call is a real call against the documented
endpoint, and without credentials the connector refuses before any call is
made. No live call has ever been made from this codebase (no credentials, no
sandbox account) — the flow is implemented, not exercised.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from auditmind_api.ingestion.application.exceptions import (
    ConnectorError,
    ConnectorNotConfiguredError,
)
from auditmind_api.ingestion.infrastructure.connectors import AccountingConnectorConfig

AUTHORIZE_URL = "https://login.xero.com/identity/connect/authorize"
TOKEN_URL = "https://identity.xero.com/connect/token"
CONNECTIONS_URL = "https://api.xero.com/connections"
API_BASE_URL = "https://api.xero.com/api.xro/2.0"

#: Read-only AP scopes — least privilege for "read supplier invoices".
SCOPES: tuple[str, ...] = (
    "offline_access",
    "openid",
    "profile",
    "email",
    "accounting.transactions.read",
    "accounting.contacts.read",
)


@dataclass(frozen=True)
class XeroConnector:
    """Config-gated Xero client. ``http_client`` is injectable so tests drive
    the token exchange and invoice calls through httpx's ``MockTransport``
    without touching the network."""

    config: AccountingConnectorConfig
    http_client: httpx.AsyncClient | None = None

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def _require_configured(self) -> None:
        if not self.config.is_configured:
            raise ConnectorNotConfiguredError(
                "Xero is not configured: set AUDITMIND_XERO_CLIENT_ID, "
                "AUDITMIND_XERO_CLIENT_SECRET and AUDITMIND_XERO_REDIRECT_URI "
                "(or the matching Key Vault secrets). CSV/Excel import is the "
                "working ingestion path until then."
            )

    def authorization_url(self, state: str) -> str:
        """The OAuth2 authorisation URL to redirect the user to. Pure URL
        building — works without credentials being valid, but refuses when
        they are absent entirely (there is no app to authorise against)."""
        self._require_configured()
        query = urlencode(
            {
                "client_id": self.config.client_id,
                "redirect_uri": self.config.redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def _client(self) -> httpx.AsyncClient:
        return self.http_client or httpx.AsyncClient(timeout=30.0)

    async def exchange_code(self, code: str) -> dict[str, Any]:
        """Exchanges an authorisation code for tokens (real token endpoint).
        Returns the token response — the caller must NOT persist it: this
        codebase has no token store yet, so the callback endpoint returns
        only a status and discards the tokens (see the router)."""
        self._require_configured()
        credentials = base64.b64encode(
            f"{self.config.client_id}:{self.config.client_secret}".encode()
        ).decode()
        client = await self._client()
        try:
            response = await client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.config.redirect_uri,
                },
                headers={"Authorization": f"Basic {credentials}"},
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Xero token exchange could not reach {TOKEN_URL}: {exc}") from exc
        if response.status_code != 200:
            raise ConnectorError(f"Xero token exchange failed with HTTP {response.status_code}.")
        return response.json()  # type: ignore[no-any-return]

    async def list_connections(self, access_token: str) -> list[dict[str, Any]]:
        """Lists the Xero organisations (tenants) this token can access."""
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
            raise ConnectorError(
                f"Xero connections request could not reach {CONNECTIONS_URL}: {exc}"
            ) from exc
        if response.status_code != 200:
            raise ConnectorError(
                f"Xero connections request failed with HTTP {response.status_code}."
            )
        return response.json()  # type: ignore[no-any-return]

    async def list_invoices(self, access_token: str, tenant_id: str) -> list[dict[str, Any]]:
        """Lists supplier invoices (``Type == "ACCPAY"``) for one tenant."""
        self._require_configured()
        client = await self._client()
        try:
            response = await client.get(
                f"{API_BASE_URL}/Invoices",
                params={"where": 'Type=="ACCPAY"'},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "xero-tenant-id": tenant_id,
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(
                f"Xero invoices request could not reach {API_BASE_URL}/Invoices: {exc}"
            ) from exc
        if response.status_code != 200:
            raise ConnectorError(f"Xero invoices request failed with HTTP {response.status_code}.")
        payload = response.json()
        return list(payload.get("Invoices", []))


_XERO_DATE_RE = re.compile(r"^/Date\((\d+)([+-]\d{4})?\)/$")


def parse_xero_date(raw: Any) -> date | None:
    """Parses Xero's date forms: the Microsoft JSON date ``/Date(ms)/`` and
    plain ISO dates. Returns ``None`` when the value is not a recognisable
    date — the mapper skips that invoice rather than inventing a date."""
    if isinstance(raw, str):
        match = _XERO_DATE_RE.match(raw.strip())
        if match is not None:
            return datetime.fromtimestamp(int(match.group(1)) / 1000, tz=UTC).date()
        try:
            return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def invoices_to_transaction_records(invoices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Maps Xero ACCPAY invoices onto the transaction-record shape
    ``RiskService.import_transactions`` accepts. Pure function — no I/O, so
    it is testable against fixture payloads without credentials.

    Skips (rather than guessing at) invoices that are not ACCPAY, have no
    usable date, or have no total — a skipped invoice is a missing import,
    not a wrong one. ``bank_account`` is not a Xero invoice field, so it is
    absent from ``raw_payload`` here (the file-import column requirement does
    not apply to connector imports)."""
    records: list[dict[str, Any]] = []
    for invoice in invoices:
        if invoice.get("Type") != "ACCPAY":
            continue
        total = invoice.get("Total")
        if total is None:
            continue
        txn_date = parse_xero_date(invoice.get("Date"))
        if txn_date is None:
            continue
        contact = invoice.get("Contact") or {}
        vendor_name = contact.get("Name") if isinstance(contact, dict) else None
        if not vendor_name:
            continue
        records.append(
            {
                "amount": Decimal(str(total)),
                "currency": str(invoice.get("CurrencyCode") or "USD"),
                "source_system": "xero",
                "transaction_date": txn_date,
                "raw_payload": {
                    "vendor_name": str(vendor_name),
                    "invoice_number": str(invoice.get("InvoiceNumber") or ""),
                    "xero_invoice_id": str(invoice.get("InvoiceID") or ""),
                    "status": str(invoice.get("Status") or ""),
                },
            }
        )
    return records
