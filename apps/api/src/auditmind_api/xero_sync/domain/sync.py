"""Sync planning — which Xero resources sync, how their rows map onto
transactions, and how a run proves itself against Xero.

Pure functions, no I/O. The mapping rules mirror the Phase 1 ingestion
connector's ``invoices_to_transaction_records`` (same skip-rather-than-guess
policy) but live here, in this context: bounded contexts never import each
other's internals, so the mapping is duplicated deliberately and the reason
is recorded here rather than silently shared.

Endpoints (Xero Accounting API, ``https://api.xero.com/api.xro/2.0``):

- Contacts ``GET /Contacts`` — ``If-Modified-Since`` deltas.
- Invoices ``GET /Invoices`` — sales invoices (``Type == "ACCREC"``) and
  bills (``Type == "ACCPAY"``) are the same endpoint; the sync stores them
  under two resources so the reconciliation can show each side separately.
- Accounts ``GET /Accounts`` — the chart of accounts.
- Bank transactions ``GET /BankTransactions``.
- Trial balance ``GET /Reports/TrialBalance`` — the balance proof.

Deliberately never called: ``GET /Journals`` — the Journals endpoint is
premium/Advanced-tier only (needs use-case approval). There is no code path
in this context that builds a ``/Journals`` URL; a test asserts that.
Bank reconciliation stays inside Xero — this context never claims it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from auditmind_api.xero_sync.domain.entities import (
    ReconciliationProof,
    ResourceResult,
    SyncResource,
)

API_BASE_URL = "https://api.xero.com/api.xro/2.0"

#: Granular read-only scopes (Xero's granular scopes, April 2026; the old
#: broad scopes remain valid until September 2027). Least privilege for a
#: read-first sync: transactions + contacts + settings (Organisation, i.e.
#: lock dates) + reports (trial balance). No write scope is ever requested.
SCOPES: tuple[str, ...] = (
    "offline_access",
    "openid",
    "profile",
    "email",
    "accounting.transactions.read",
    "accounting.contacts.read",
    "accounting.settings.read",
    "accounting.reports.read",
)

#: Resource -> (path, whether it supports If-Modified-Since deltas).
RESOURCE_ENDPOINTS: dict[SyncResource, tuple[str, bool]] = {
    SyncResource.CONTACTS: ("/Contacts", True),
    SyncResource.INVOICES: ("/Invoices", True),
    SyncResource.BILLS: ("/Invoices", True),
    SyncResource.ACCOUNTS: ("/Accounts", True),
    SyncResource.BANK_TRANSACTIONS: ("/BankTransactions", True),
    SyncResource.TRIAL_BALANCE: ("/Reports/TrialBalance", False),
}

#: The order a sync runs resources in: reference data first, then the
#: transactional data the rule engine reads, then the balance proof last.
SYNC_ORDER: tuple[SyncResource, ...] = (
    SyncResource.CONTACTS,
    SyncResource.ACCOUNTS,
    SyncResource.INVOICES,
    SyncResource.BILLS,
    SyncResource.BANK_TRANSACTIONS,
    SyncResource.TRIAL_BALANCE,
)

#: Resources whose rows become risk transactions (the rule engine's input).
TRANSACTION_RESOURCES: frozenset[SyncResource] = frozenset(
    {SyncResource.INVOICES, SyncResource.BILLS, SyncResource.BANK_TRANSACTIONS}
)


@dataclass(frozen=True)
class TrialBalanceTotals:
    total_debit: Decimal | None
    total_credit: Decimal | None

    @property
    def balanced(self) -> bool | None:
        if self.total_debit is None or self.total_credit is None:
            return None
        return self.total_debit == self.total_credit


def resource_path(resource: SyncResource) -> str:
    return RESOURCE_ENDPOINTS[resource][0]


def resource_supports_deltas(resource: SyncResource) -> bool:
    return RESOURCE_ENDPOINTS[resource][1]


_XERO_DATE_RE = re.compile(r"^/Date\((\d+)([+-]\d{4})?\)/$")


def parse_xero_date(raw: Any) -> date | None:
    """Parses Xero's date forms: the Microsoft JSON date ``/Date(ms)/`` and
    plain ISO dates. Returns ``None`` when the value is not a recognisable
    date — the mapper skips that record rather than inventing a date."""
    if isinstance(raw, str):
        match = _XERO_DATE_RE.match(raw.strip())
        if match is not None:
            return datetime.fromtimestamp(int(match.group(1)) / 1000, tz=UTC).date()
        try:
            return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def parse_xero_datetime(raw: Any) -> datetime | None:
    """Parses Xero's ``UpdatedDateUTC`` form (``/Date(ms)/`` or ISO) into an
    aware UTC datetime — the incremental-sync watermark."""
    if isinstance(raw, str):
        match = _XERO_DATE_RE.match(raw.strip())
        if match is not None:
            return datetime.fromtimestamp(int(match.group(1)) / 1000, tz=UTC)
        try:
            parsed = datetime.strptime(raw.strip()[:19], "%Y-%m-%dT%H:%M:%S")
            return parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _decimal(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def map_invoice_to_transaction(invoice: dict[str, Any]) -> dict[str, Any] | None:
    """Maps one Xero invoice (ACCREC sale or ACCPAY bill) onto the
    transaction-record shape ``RiskService.import_transactions`` accepts.

    Skips (rather than guessing at) invoices with no usable date, no total,
    or no vendor/contact name — a skipped invoice is a missing import, not a
    wrong one. The Xero id and number travel in ``raw_payload`` so the sync
    can dedupe re-imports by ``xero_invoice_id``."""
    total = _decimal(invoice.get("Total"))
    if total is None:
        return None
    txn_date = parse_xero_date(invoice.get("Date"))
    if txn_date is None:
        return None
    contact = invoice.get("Contact") or {}
    vendor_name = contact.get("Name") if isinstance(contact, dict) else None
    if not vendor_name:
        return None
    return {
        "amount": total,
        "currency": str(invoice.get("CurrencyCode") or "USD"),
        "source_system": "xero",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "invoice_number": str(invoice.get("InvoiceNumber") or ""),
            "xero_invoice_id": str(invoice.get("InvoiceID") or ""),
            "xero_type": str(invoice.get("Type") or ""),
            "status": str(invoice.get("Status") or ""),
        },
    }


def map_bank_transaction_to_transaction(record: dict[str, Any]) -> dict[str, Any] | None:
    """Maps one Xero bank transaction (RECEIVE/SPEND) onto a transaction
    record. The counterparty is the contact name when present, else the bank
    account name — a bank transaction with neither is skipped, not guessed."""
    total = _decimal(record.get("Total"))
    if total is None:
        total = _decimal(record.get("Amount"))
    if total is None:
        return None
    txn_date = parse_xero_date(record.get("Date"))
    if txn_date is None:
        return None
    contact = record.get("Contact") or {}
    vendor_name = contact.get("Name") if isinstance(contact, dict) else None
    if not vendor_name:
        account = record.get("BankAccount") or {}
        vendor_name = account.get("Name") if isinstance(account, dict) else None
    if not vendor_name:
        return None
    return {
        "amount": total,
        "currency": str(record.get("CurrencyCode") or "USD"),
        "source_system": "xero",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "xero_bank_transaction_id": str(record.get("BankTransactionID") or ""),
            "xero_type": str(record.get("Type") or ""),
            "status": str(record.get("Status") or ""),
            "reference": str(record.get("Reference") or ""),
        },
    }


def extract_trial_balance_totals(report: dict[str, Any]) -> TrialBalanceTotals:
    """Pulls total debit/credit out of a TrialBalance report payload. Xero
    returns rows with a ``Value`` per account and a final totals row; the
    totals are found by walking ``Rows`` recursively for a row whose title
    mentions "Total". Returns ``None`` totals when the report carries no
    totals row — the proof then reports ``balanced: null`` (unknown), never
    a fabricated equality."""
    total_debit: Decimal | None = None
    total_credit: Decimal | None = None

    def walk(rows: list[dict[str, Any]]) -> None:
        nonlocal total_debit, total_credit
        for row in rows:
            if not isinstance(row, dict):
                continue
            cells = row.get("Cells") or []
            title = ""
            if row.get("RowType") == "Header":
                continue
            cells_text = [str(c.get("Value", "")) for c in cells if isinstance(c, dict)]
            if cells_text:
                title = cells_text[0]
            if "total" in title.lower() and len(cells_text) >= 3:
                total_debit = _decimal(cells_text[1])
                total_credit = _decimal(cells_text[2])
            nested = row.get("Rows")
            if isinstance(nested, list):
                walk([r for r in nested if isinstance(r, dict)])

    rows = report.get("Rows")
    if isinstance(rows, list):
        walk([r for r in rows if isinstance(r, dict)])
    return TrialBalanceTotals(total_debit=total_debit, total_credit=total_credit)


def build_reconciliation(
    *,
    results: list[ResourceResult],
    trial_balance: TrialBalanceTotals,
    is_demo_company: bool,
) -> ReconciliationProof:
    """Builds the reconciliation proof for a sync run. ``balanced`` is true
    only when every resource's stored count equals Xero's count *and* the
    trial balance (when present) balances — a run that cannot prove itself
    says so in the proof, not in a footnote."""
    per_resource: dict[str, dict[str, object]] = {}
    counts_match = True
    for result in results:
        per_resource[result.resource.value] = {
            "xero_count": result.xero_count,
            "stored_count": result.stored_count,
            "imported_transactions": result.imported_transactions,
            "skipped_already_imported": result.skipped_already_imported,
            "error": result.error,
        }
        if result.error is not None or result.xero_count != result.stored_count:
            counts_match = False
    tb_balanced = trial_balance.balanced
    balanced = counts_match and (tb_balanced is not False)
    return ReconciliationProof(
        per_resource=per_resource,
        trial_balance_total_debit=trial_balance.total_debit,
        trial_balance_total_credit=trial_balance.total_credit,
        trial_balance_balanced=tb_balanced,
        is_demo_company=is_demo_company,
        balanced=balanced,
    )
