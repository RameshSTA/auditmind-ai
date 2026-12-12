"""MYOB connector — MYOB Business API (AccountRight / MYOB Business files).

API surface (MYOB Business API docs, developer.myob.com and
apisupport.myob.com, verified 3 Dec 2026 — note the March 2025 scope change:
the legacy ``CompanyFile`` scope is deprecated for new API keys; granular
``sme-*`` scopes are required):

- Authorisation: ``GET https://secure.myob.com/oauth2/account/authorize``
  (``client_id``, ``redirect_uri``, ``response_type=code``, ``scope``,
  ``prompt=consent`` — ``prompt=consent`` is required for the company-file
  GUID (``businessId``) to be returned in the redirect).
- Token exchange: ``POST https://secure.myob.com/oauth2/v1/authorize``
  (``client_id``, ``client_secret``, ``grant_type=authorization_code``,
  ``code``, ``redirect_uri`` as request parameters).
- Data: ``GET https://api.myob.com/accountright/{businessId}/...`` — for AP:
  ``/Purchase/Bill`` (all bill types), ``/Purchase/Bill/Item`` and
  ``/Purchase/Bill/Service``. A bill carries ``Number`` (purchase bill
  number), ``SupplierInvoiceNumber`` (the supplier's own invoice number),
  ``Date`` (``YYYY-MM-DD HH:MM:SS``), ``Supplier.Name``, ``TotalAmount``,
  ``TotalTax``, ``Status`` and ``BillType``.
- Every data call also sends ``x-myobapi-key: <client_id>`` and
  ``x-myobapi-version: v2`` headers.
- Scopes requested (AP, least privilege): ``sme-company-file`` (required for
  all access), ``sme-purchase`` (bills, supplier payments),
  ``sme-contact`` (suppliers).

Same honesty as the Xero module: every HTTP call is a real call against the
documented endpoint, the connector refuses before any call without
credentials, and no live call has ever been made from this codebase.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from auditmind_api.ingestion.application.exceptions import (
    ConnectorError,
    ConnectorNotConfiguredError,
)
from auditmind_api.ingestion.infrastructure.connectors import AccountingConnectorConfig

AUTHORIZE_URL = "https://secure.myob.com/oauth2/account/authorize"
TOKEN_URL = "https://secure.myob.com/oauth2/v1/authorize"
API_BASE_URL = "https://api.myob.com/accountright"

#: Granular scopes (post-March 2025) — least privilege for AP.
SCOPES: tuple[str, ...] = (
    "sme-company-file",
    "sme-purchase",
    "sme-contact",
)


@dataclass(frozen=True)
class MyobConnector:
    """Config-gated MYOB client. ``http_client`` is injectable so tests drive
    the token exchange and bill calls through httpx's ``MockTransport``."""

    config: AccountingConnectorConfig
    http_client: httpx.AsyncClient | None = None

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def _require_configured(self) -> None:
        if not self.config.is_configured:
            raise ConnectorNotConfiguredError(
                "MYOB is not configured: set AUDITMIND_MYOB_CLIENT_ID, "
                "AUDITMIND_MYOB_CLIENT_SECRET and AUDITMIND_MYOB_REDIRECT_URI "
                "(or the matching Key Vault secrets). CSV/Excel import is the "
                "working ingestion path until then."
            )

    def authorization_url(self, state: str) -> str:
        """The OAuth2 authorisation URL to redirect the user to.
        ``prompt=consent`` is required for MYOB to return the company-file
        GUID (``businessId``) in the redirect."""
        self._require_configured()
        query = urlencode(
            {
                "client_id": self.config.client_id,
                "redirect_uri": self.config.redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "prompt": "consent",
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
        client = await self._client()
        try:
            response = await client.post(
                TOKEN_URL,
                params={
                    "client_id": self.config.client_id,
                    "client_secret": self.config.client_secret,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.config.redirect_uri,
                },
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"MYOB token exchange could not reach {TOKEN_URL}: {exc}") from exc
        if response.status_code != 200:
            raise ConnectorError(f"MYOB token exchange failed with HTTP {response.status_code}.")
        return response.json()  # type: ignore[no-any-return]

    async def list_purchase_bills(
        self, access_token: str, company_file_id: str, *, bill_type: str = "Item"
    ) -> list[dict[str, Any]]:
        """Lists purchase bills for one company file. ``bill_type`` is
        ``"Item"`` or ``"Service"`` (the two bill layouts with their own
        endpoints); use ``"Bill"`` for the combined endpoint."""
        self._require_configured()
        if bill_type not in ("Item", "Service", "Bill"):
            raise ValueError("bill_type must be 'Item', 'Service' or 'Bill'.")
        endpoint = (
            f"{API_BASE_URL}/{company_file_id}/Purchase/Bill"
            if bill_type == "Bill"
            else f"{API_BASE_URL}/{company_file_id}/Purchase/Bill/{bill_type}"
        )
        client = await self._client()
        try:
            response = await client.get(
                endpoint,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "x-myobapi-key": self.config.client_id,
                    "x-myobapi-version": "v2",
                    "Accept": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(
                f"MYOB purchase-bill request could not reach {endpoint}: {exc}"
            ) from exc
        if response.status_code != 200:
            raise ConnectorError(
                f"MYOB purchase-bill request failed with HTTP {response.status_code}."
            )
        payload = response.json()
        if isinstance(payload, list):
            return payload
        return list(payload.get("Items", []))


def parse_myob_date(raw: Any) -> date | None:
    """Parses MYOB's ``YYYY-MM-DD HH:MM:SS`` bill dates (time part ignored).
    Returns ``None`` when the value is not a recognisable date."""
    if isinstance(raw, str):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(raw.strip(), fmt).date()
            except ValueError:
                continue
    return None


def bills_to_transaction_records(
    bills: list[dict[str, Any]], *, currency: str = "AUD"
) -> list[dict[str, Any]]:
    """Maps MYOB purchase bills onto the transaction-record shape
    ``RiskService.import_transactions`` accepts. Pure function — no I/O.

    The invoice number is the supplier's own ``SupplierInvoiceNumber`` when
    present (the number the audit matches against the document), falling back
    to MYOB's ``Number``. Bills carry no per-bill currency, so ``currency``
    defaults to ``AUD`` (MYOB is an AU product; a deployment whose company
    file is multi-currency should pass the file's currency explicitly) and is
    recorded in ``raw_payload``. Bills with no usable date or no total are
    skipped, not guessed at. ``bank_account`` is not a MYOB bill field, so it
    is absent from ``raw_payload`` here."""
    records: list[dict[str, Any]] = []
    for bill in bills:
        total = bill.get("TotalAmount")
        if total is None:
            continue
        txn_date = parse_myob_date(bill.get("Date"))
        if txn_date is None:
            continue
        supplier = bill.get("Supplier") or {}
        vendor_name = supplier.get("Name") if isinstance(supplier, dict) else None
        if not vendor_name:
            continue
        invoice_number = bill.get("SupplierInvoiceNumber") or bill.get("Number") or ""
        records.append(
            {
                "amount": Decimal(str(total)),
                "currency": currency,
                "source_system": "myob",
                "transaction_date": txn_date,
                "raw_payload": {
                    "vendor_name": str(vendor_name),
                    "invoice_number": str(invoice_number),
                    "myob_bill_uid": str(bill.get("UID") or ""),
                    "myob_bill_number": str(bill.get("Number") or ""),
                    "status": str(bill.get("Status") or ""),
                },
            }
        )
    return records
