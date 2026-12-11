"""Unit tests for the Xero + MYOB connectors (Phase 1, item 9).

No network, no credentials: the OAuth2 token exchange and data calls run
through httpx's MockTransport, and the mapping functions run against fixture
payloads shaped like the real provider responses.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from auditmind_api.ingestion.application.exceptions import (
    ConnectorError,
    ConnectorNotConfiguredError,
)
from auditmind_api.ingestion.infrastructure.connectors import AccountingConnectorConfig
from auditmind_api.ingestion.infrastructure.connectors.myob import (
    MyobConnector,
    bills_to_transaction_records,
    parse_myob_date,
)
from auditmind_api.ingestion.infrastructure.connectors.xero import (
    XeroConnector,
    invoices_to_transaction_records,
    parse_xero_date,
)

CONFIGURED = AccountingConnectorConfig(
    client_id="test-client-id",
    client_secret="test-client-secret",
    redirect_uri="https://app.example.com/integrations/xero/callback",
)
UNCONFIGURED = AccountingConnectorConfig(client_id="", client_secret="", redirect_uri="")


class TestXeroAuthorizationUrl:
    def test_builds_the_documented_authorize_url(self) -> None:
        url = XeroConnector(CONFIGURED).authorization_url("state-123")
        parsed = urlparse(url)
        assert parsed.scheme == "https"
        assert parsed.netloc == "login.xero.com"
        assert parsed.path == "/identity/connect/authorize"
        query = parse_qs(parsed.query)
        assert query["client_id"] == ["test-client-id"]
        assert query["response_type"] == ["code"]
        assert query["state"] == ["state-123"]
        assert "accounting.transactions.read" in query["scope"][0]
        assert "offline_access" in query["scope"][0]

    def test_refuses_cleanly_when_unconfigured(self) -> None:
        with pytest.raises(ConnectorNotConfiguredError, match="AUDITMIND_XERO_CLIENT_ID"):
            XeroConnector(UNCONFIGURED).authorization_url("state-123")


class TestMyobAuthorizationUrl:
    def test_builds_the_documented_authorize_url_with_prompt_consent(self) -> None:
        url = MyobConnector(CONFIGURED).authorization_url("state-456")
        parsed = urlparse(url)
        assert parsed.netloc == "secure.myob.com"
        assert parsed.path == "/oauth2/account/authorize"
        query = parse_qs(parsed.query)
        assert query["response_type"] == ["code"]
        assert query["prompt"] == ["consent"]  # required to get businessId back
        assert "sme-purchase" in query["scope"][0]
        assert "sme-company-file" in query["scope"][0]

    def test_refuses_cleanly_when_unconfigured(self) -> None:
        with pytest.raises(ConnectorNotConfiguredError, match="AUDITMIND_MYOB_CLIENT_ID"):
            MyobConnector(UNCONFIGURED).authorization_url("state-456")


def _mock_xero_token_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/connect/token"
        assert request.headers["Authorization"].startswith("Basic ")
        return httpx.Response(
            200,
            json={
                "access_token": "token-abc",
                "refresh_token": "refresh-abc",
                "expires_in": 1800,
                "token_type": "Bearer",
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_xero_exchange_code_posts_to_the_real_token_endpoint() -> None:
    connector = XeroConnector(CONFIGURED, http_client=_mock_xero_token_client())
    tokens = await connector.exchange_code("auth-code-123")
    assert tokens["access_token"] == "token-abc"
    assert tokens["token_type"] == "Bearer"


async def test_xero_exchange_code_refuses_when_unconfigured() -> None:
    connector = XeroConnector(UNCONFIGURED, http_client=_mock_xero_token_client())
    with pytest.raises(ConnectorNotConfiguredError):
        await connector.exchange_code("auth-code-123")


async def test_xero_exchange_code_surfaces_provider_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    connector = XeroConnector(
        CONFIGURED, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ConnectorError, match="HTTP 400"):
        await connector.exchange_code("bad-code")


def _mock_xero_invoices_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api.xro/2.0/Invoices"
        assert request.headers["xero-tenant-id"] == "tenant-1"
        assert request.url.params["where"] == 'Type=="ACCPAY"'
        return httpx.Response(
            200,
            json={
                "Invoices": [
                    {
                        "InvoiceID": "inv-1",
                        "InvoiceNumber": "INV-10456",
                        "Type": "ACCPAY",
                        "Status": "AUTHORISED",
                        "Contact": {"Name": "Meridian Logistics"},
                        "Date": "/Date(1770604800000)/",
                        "Total": 2321.70,
                        "CurrencyCode": "USD",
                    },
                    {
                        "InvoiceID": "inv-2",
                        "InvoiceNumber": "INV-200",
                        "Type": "ACCREC",  # receivable — not AP, must be skipped
                        "Status": "AUTHORISED",
                        "Contact": {"Name": "Someone Else"},
                        "Date": "/Date(1770604800000)/",
                        "Total": 100.00,
                        "CurrencyCode": "USD",
                    },
                ]
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_xero_list_invoices_calls_the_accounting_api() -> None:
    connector = XeroConnector(CONFIGURED, http_client=_mock_xero_invoices_client())
    invoices = await connector.list_invoices("token-abc", "tenant-1")
    assert len(invoices) == 2
    assert invoices[0]["InvoiceNumber"] == "INV-10456"


class TestXeroMapping:
    def test_maps_accpay_invoices_and_skips_the_rest(self) -> None:
        invoices = [
            {
                "InvoiceID": "inv-1",
                "InvoiceNumber": "INV-10456",
                "Type": "ACCPAY",
                "Status": "AUTHORISED",
                "Contact": {"Name": "Meridian Logistics"},
                "Date": "/Date(1770604800000)/",
                "Total": 2321.70,
                "CurrencyCode": "USD",
            },
            {"Type": "ACCREC", "InvoiceNumber": "INV-200", "Total": 100.0},
            {"Type": "ACCPAY", "InvoiceNumber": "INV-201", "Total": None},
            {"Type": "ACCPAY", "InvoiceNumber": "INV-202", "Total": 50.0, "Date": "garbage"},
        ]
        records = invoices_to_transaction_records(invoices)
        assert len(records) == 1
        record = records[0]
        assert record["amount"] == Decimal("2321.70")
        assert record["currency"] == "USD"
        assert record["source_system"] == "xero"
        assert record["transaction_date"] == date(2026, 2, 9)
        assert record["raw_payload"]["vendor_name"] == "Meridian Logistics"
        assert record["raw_payload"]["invoice_number"] == "INV-10456"

    def test_parses_xero_ms_json_dates(self) -> None:
        assert parse_xero_date("/Date(1770604800000)/") == date(2026, 2, 9)
        assert parse_xero_date("2026-02-09") == date(2026, 2, 9)
        assert parse_xero_date("not a date") is None
        assert parse_xero_date(None) is None


async def test_myob_exchange_code_posts_to_the_real_token_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/oauth2/v1/authorize"
        assert request.url.params["grant_type"] == "authorization_code"
        assert request.url.params["code"] == "auth-code-789"
        return httpx.Response(200, json={"access_token": "myob-token", "expires_in": 1200})

    connector = MyobConnector(
        CONFIGURED, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    tokens = await connector.exchange_code("auth-code-789")
    assert tokens["access_token"] == "myob-token"


def _mock_myob_bills_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/accountright/cf-1/Purchase/Bill/Item"
        assert request.headers["x-myobapi-key"] == "test-client-id"
        assert request.headers["x-myobapi-version"] == "v2"
        return httpx.Response(
            200,
            json={
                "Items": [
                    {
                        "UID": "bill-uid-1",
                        "Number": "15",
                        "SupplierInvoiceNumber": "INV-10456",
                        "Date": "2026-02-09 13:33:02",
                        "Supplier": {"Name": "Meridian Logistics"},
                        "TotalAmount": 2321.70,
                        "TotalTax": 0.0,
                        "Status": "Open",
                    }
                ]
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_myob_list_purchase_bills_calls_the_api() -> None:
    connector = MyobConnector(CONFIGURED, http_client=_mock_myob_bills_client())
    bills = await connector.list_purchase_bills("myob-token", "cf-1")
    assert len(bills) == 1
    assert bills[0]["SupplierInvoiceNumber"] == "INV-10456"


class TestMyobMapping:
    def test_maps_bills_preferring_supplier_invoice_number(self) -> None:
        bills = [
            {
                "UID": "bill-uid-1",
                "Number": "15",
                "SupplierInvoiceNumber": "INV-10456",
                "Date": "2026-02-09 13:33:02",
                "Supplier": {"Name": "Meridian Logistics"},
                "TotalAmount": 2321.70,
                "Status": "Open",
            },
            {
                "UID": "bill-uid-2",
                "Number": "16",
                "SupplierInvoiceNumber": "",
                "Date": "2026-02-10 00:00:00",
                "Supplier": {"Name": "Acme Supplies"},
                "TotalAmount": 5000.00,
                "Status": "Open",
            },
            {"Number": "17", "Date": "2026-02-11 00:00:00", "TotalAmount": 10.0},  # no supplier
        ]
        records = bills_to_transaction_records(bills)
        assert len(records) == 2
        assert records[0]["raw_payload"]["invoice_number"] == "INV-10456"
        assert records[0]["transaction_date"] == date(2026, 2, 9)
        assert records[0]["amount"] == Decimal("2321.70")
        assert records[0]["currency"] == "AUD"
        assert records[0]["source_system"] == "myob"
        # No supplier invoice number: falls back to MYOB's bill number.
        assert records[1]["raw_payload"]["invoice_number"] == "16"

    def test_parses_myob_bill_dates(self) -> None:
        assert parse_myob_date("2026-02-09 13:33:02") == date(2026, 2, 9)
        assert parse_myob_date("2026-02-09") == date(2026, 2, 9)
        assert parse_myob_date("garbage") is None
