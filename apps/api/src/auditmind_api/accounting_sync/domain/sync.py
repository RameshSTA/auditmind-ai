"""Sync planning — which provider resources sync, how their rows map onto
transactions, and how a run proves itself against the provider.

Pure functions, no I/O. The mapping rules mirror the Xero sync context's
``sync.py`` (same skip-rather-than-guess policy) but live here, in this
context: bounded contexts never import each other's internals, so the
mapping is duplicated deliberately and the reason is recorded here rather
than silently shared.

QuickBooks Online (v3 API, ``https://quickbooks.api.intuit.com/v3/company/{realmId}``,
sandbox ``https://sandbox-quickbooks.api.intuit.com/v3/company/{realmId}``;
verified against Intuit's developer docs via search 3 Dec 2026):
- Query: ``GET /query?query=SELECT * FROM <Entity> WHERE ... STARTPOSITION n
  MAXRESULTS 1000`` (max 1,000/query). Incremental filter:
  ``MetaData.LastUpdatedTime > '<ISO>'``.
- Contacts: ``Customer`` + ``Vendor`` (both map to the contacts resource).
- Invoices: ``Invoice`` (sales). Bills: ``Bill`` (supplier bills).
- Accounts: ``Account`` (chart of accounts).
- Bank transactions: ``Purchase`` (spend, incl. bank/CC) + ``Deposit``
  (money in) — QuickBooks has no single "bank transactions" entity; the
  two queries together are the bank movement the rule engine reads.
- Trial balance: ``GET /reports/TrialBalance`` — Rows/ColData report
  object; totals row carries debit then credit.
- Deliberately never called: any ``SELECT * FROM JournalEntry`` (journals
  are the raw ledger — the trial-balance proof is the balance check, same
  policy as Xero's Journals rule), the ``/batch`` endpoint, and any
  POST/PUT/DELETE. The clients enforce this with an allowlist (see the
  client modules); a test asserts a journal/batch call is refused before
  any HTTP is made.

MYOB Business API (``https://api.myob.com/accountright/{businessId}``;
verified against MYOB's developer docs and integration guides via search
3 Dec 2026 — MYOB's full reference is behind a developer login, so each
endpoint below carries its verification note in the docs):
- Contacts: ``GET /Contact/Customer`` + ``GET /Contact/Supplier``.
- Invoices: ``GET /Sale/Invoice`` (GET-only combined endpoint).
- Bills: ``GET /Purchase/Bill`` (combined endpoint; Item/Service variants
  exist — the combined endpoint is the read path).
- Accounts: ``GET /GeneralLedger/Account``.
- Bank transactions: ``GET /Banking/SpendMoneyTxn`` + ``GET
  /Banking/ReceiveMoneyTxn``.
- Trial balance: ``GET /GeneralLedger/TrialBalance``. This endpoint is
  documented in MYOB's API reference listings; if a company file answers
  404 the sync records the trial balance as unknown (``balanced: null``),
  never as balanced — the proof says what it could not prove.
- Pagination: OData ``$top`` / ``$skip``. Incremental filter:
  ``$filter=LastModified gt datetime'...'``.
- Deliberately never called: ``GET /GeneralLedger/JournalTransaction``
  (journals — same policy as above) and any POST/PUT/DELETE. The client
  enforces this with an allowlist.
- Every data call sends ``x-myobapi-key: <client_id>`` and
  ``x-myobapi-version: v2`` headers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from auditmind_api.accounting_sync.domain.entities import (
    Provider,
    ReconciliationProof,
    ResourceResult,
    SyncResource,
)

QB_API_BASE_URL = "https://quickbooks.api.intuit.com/v3/company"
QB_SANDBOX_BASE_URL = "https://sandbox-quickbooks.api.intuit.com/v3/company"
QB_AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
QB_TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"

#: QuickBooks offers no read-only accounting scope: the only accounting
#: scope is ``com.intuit.quickbooks.accounting`` (read/write). This sync
#: requests it and never writes — the read-first guarantee is enforced by
#: the client's allowlist (GET-only, no batch, no journals), not by the
#: scope, and the docs say so plainly.
QB_SCOPES: tuple[str, ...] = ("com.intuit.quickbooks.accounting",)
#: QuickBooks minor version: Intuit treats minor versions 1–74 as 75 since
#: 1 Aug 2025, so 75 is requested explicitly.
QB_MINOR_VERSION = 75

MYOB_API_BASE_URL = "https://api.myob.com/accountright"
MYOB_AUTHORIZE_URL = "https://secure.myob.com/oauth2/account/authorize"
MYOB_TOKEN_URL = "https://secure.myob.com/oauth2/v1/authorize"

#: Granular scopes (post-March 2025) — least privilege for a read-first sync.
#: ``sme-company-file`` is required for all access. If a company file
#: answers 403 on the bank-transaction endpoints, the deployment may need an
#: additional banking scope — verify in the MYOB developer portal; the sync
#: records that resource as failed, never silently skipped.
MYOB_SCOPES: tuple[str, ...] = (
    "sme-company-file",
    "sme-general-ledger",
    "sme-sale",
    "sme-purchase",
    "sme-contact",
)

#: QuickBooks entity per resource (contacts and bank transactions need two
#: queries each — see the module docstring).
QB_ENTITIES: dict[SyncResource, tuple[str, ...]] = {
    SyncResource.CONTACTS: ("Customer", "Vendor"),
    SyncResource.INVOICES: ("Invoice",),
    SyncResource.BILLS: ("Bill",),
    SyncResource.ACCOUNTS: ("Account",),
    SyncResource.BANK_TRANSACTIONS: ("Purchase", "Deposit"),
    SyncResource.TRIAL_BALANCE: ("TrialBalance",),
}

#: MYOB path per resource (contacts and bank transactions need two calls each).
MYOB_PATHS: dict[SyncResource, tuple[str, ...]] = {
    SyncResource.CONTACTS: ("/Contact/Customer", "/Contact/Supplier"),
    SyncResource.INVOICES: ("/Sale/Invoice",),
    SyncResource.BILLS: ("/Purchase/Bill",),
    SyncResource.ACCOUNTS: ("/GeneralLedger/Account",),
    SyncResource.BANK_TRANSACTIONS: (
        "/Banking/SpendMoneyTxn",
        "/Banking/ReceiveMoneyTxn",
    ),
    SyncResource.TRIAL_BALANCE: ("/GeneralLedger/TrialBalance",),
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


def _decimal(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def parse_provider_datetime(raw: Any) -> datetime | None:
    """Parses the providers' updated timestamps into an aware UTC datetime —
    the incremental-sync watermark. QuickBooks: ISO ``2026-01-02T03:04:05Z``
    (``MetaData.LastUpdatedTime``). MYOB: ``YYYY-MM-DD HH:MM:SS`` or ISO
    (``LastModified``). Returns ``None`` when unrecognised."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(text.replace("Z", "+0000"), fmt)
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
        except ValueError:
            continue
    return None


def parse_provider_date(raw: Any) -> date | None:
    """Parses a provider transaction date (``YYYY-MM-DD``, or a datetime
    whose date part is used). Returns ``None`` when unrecognised."""
    if isinstance(raw, str):
        try:
            return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


# --- QuickBooks mapping ------------------------------------------------------


def _qb_name(ref: Any) -> str | None:
    if isinstance(ref, dict):
        name = ref.get("name") or ref.get("value")
        return str(name) if name else None
    return None


def map_quickbooks_invoice_to_transaction(
    invoice: dict[str, Any], *, kind: str
) -> dict[str, Any] | None:
    """Maps one QuickBooks ``Invoice`` (``kind="invoice"``) or ``Bill``
    (``kind="bill"``) onto the transaction-record shape
    ``RiskService.import_transactions`` accepts.

    Skips (rather than guessing at) records with no usable date, no total,
    or no customer/vendor name. The QuickBooks id travels in
    ``raw_payload`` so the sync can dedupe re-imports."""
    total = _decimal(invoice.get("TotalAmt"))
    if total is None:
        return None
    txn_date = parse_provider_date(invoice.get("TxnDate"))
    if txn_date is None:
        return None
    ref = invoice.get("CustomerRef") if kind == "invoice" else invoice.get("VendorRef")
    vendor_name = _qb_name(ref)
    if not vendor_name:
        return None
    doc_number = invoice.get("DocNumber") or ""
    return {
        "amount": total,
        "currency": str(invoice.get("CurrencyRef", {}).get("value") or "AUD")
        if isinstance(invoice.get("CurrencyRef"), dict)
        else "AUD",
        "source_system": "quickbooks",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "invoice_number": str(doc_number),
            "quickbooks_id": str(invoice.get("Id") or ""),
            "quickbooks_kind": kind,
            "status": str(invoice.get("TxnStatus") or ""),
        },
    }


def map_quickbooks_bank_to_transaction(record: dict[str, Any]) -> dict[str, Any] | None:
    """Maps one QuickBooks ``Purchase`` or ``Deposit`` onto a transaction
    record. The counterparty is the vendor/customer ref when present, else
    the bank account ref — a record with neither is skipped, not guessed."""
    total = _decimal(record.get("TotalAmt"))
    if total is None:
        return None
    txn_date = parse_provider_date(record.get("TxnDate"))
    if txn_date is None:
        return None
    vendor_name = (
        _qb_name(record.get("EntityRef"))
        or _qb_name(record.get("VendorRef"))
        or _qb_name(record.get("AccountRef"))
    )
    if not vendor_name:
        return None
    return {
        "amount": total,
        "currency": "AUD",
        "source_system": "quickbooks",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "quickbooks_id": str(record.get("Id") or ""),
            "quickbooks_kind": "bank",
            "status": str(record.get("TxnStatus") or ""),
        },
    }


def extract_quickbooks_trial_balance_totals(report: dict[str, Any]) -> TrialBalanceTotals:
    """Pulls total debit/credit out of a QuickBooks TrialBalance report
    payload. The report is Rows of ColData; the totals row is the row whose
    first cell mentions "Total" and whose remaining cells are the debit and
    credit totals. Returns ``None`` totals when the report carries no totals
    row — the proof then reports ``balanced: null`` (unknown), never a
    fabricated equality."""
    total_debit: Decimal | None = None
    total_credit: Decimal | None = None

    def walk(rows: list[dict[str, Any]]) -> None:
        nonlocal total_debit, total_credit
        for row in rows:
            if not isinstance(row, dict):
                continue
            col_data = row.get("ColData") or []
            values = [str(c.get("value", "")) for c in col_data if isinstance(c, dict)]
            if values and "total" in values[0].lower() and len(values) >= 3:
                total_debit = _decimal(values[1])
                total_credit = _decimal(values[2])
            nested = row.get("Rows")
            if isinstance(nested, dict):
                inner = nested.get("Row")
                if isinstance(inner, list):
                    walk([r for r in inner if isinstance(r, dict)])

    rows = report.get("Rows")
    if isinstance(rows, dict):
        inner = rows.get("Row")
        if isinstance(inner, list):
            walk([r for r in inner if isinstance(r, dict)])
    return TrialBalanceTotals(total_debit=total_debit, total_credit=total_credit)


# --- MYOB mapping ------------------------------------------------------------


def map_myob_invoice_to_transaction(invoice: dict[str, Any], *, kind: str) -> dict[str, Any] | None:
    """Maps one MYOB sale invoice (``kind="invoice"``) or purchase bill
    (``kind="bill"``) onto the transaction-record shape. MYOB sale invoices
    carry ``Customer`` + ``TotalAmount``; bills carry ``Supplier`` +
    ``TotalAmount``. Skips records with no usable date, no total, or no
    counterparty name. The supplier's own invoice number is preferred for
    bills (``SupplierInvoiceNumber``), falling back to MYOB's ``Number``."""
    total = _decimal(invoice.get("TotalAmount"))
    if total is None:
        return None
    txn_date = parse_provider_date(invoice.get("Date"))
    if txn_date is None:
        return None
    party = invoice.get("Customer") or invoice.get("Supplier") or {}
    vendor_name = party.get("Name") if isinstance(party, dict) else None
    if not vendor_name:
        return None
    invoice_number = (
        invoice.get("SupplierInvoiceNumber") or invoice.get("Number") or ""
        if kind == "bill"
        else invoice.get("Number") or ""
    )
    return {
        "amount": total,
        "currency": "AUD",
        "source_system": "myob",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "invoice_number": str(invoice_number),
            "myob_uid": str(invoice.get("UID") or ""),
            "myob_number": str(invoice.get("Number") or ""),
            "myob_kind": kind,
            "status": str(invoice.get("Status") or ""),
        },
    }


def map_myob_bank_to_transaction(record: dict[str, Any]) -> dict[str, Any] | None:
    """Maps one MYOB SpendMoney / ReceiveMoney transaction onto a transaction
    record. The counterparty is the payee/payer name when present, else the
    bank account name — a record with neither is skipped, not guessed."""
    total = _decimal(record.get("TotalAmount")) or _decimal(record.get("Amount"))
    if total is None:
        return None
    txn_date = parse_provider_date(record.get("Date"))
    if txn_date is None:
        return None
    payee = record.get("Payee") or record.get("Payer") or {}
    vendor_name = payee.get("Name") if isinstance(payee, dict) else None
    if not vendor_name:
        account = record.get("BankAccount") or record.get("Account") or {}
        vendor_name = account.get("Name") if isinstance(account, dict) else None
    if not vendor_name:
        return None
    return {
        "amount": total,
        "currency": "AUD",
        "source_system": "myob",
        "transaction_date": txn_date,
        "raw_payload": {
            "vendor_name": str(vendor_name),
            "myob_uid": str(record.get("UID") or ""),
            "myob_kind": "bank",
            "status": str(record.get("Status") or ""),
        },
    }


def extract_myob_trial_balance_totals(report: Any) -> TrialBalanceTotals:
    """Pulls total debit/credit out of a MYOB TrialBalance payload. MYOB
    returns a list of account rows (each with ``Debit`` / ``Credit`` or a
    ``Balance``) or an object with a totals row. The totals are the sums of
    the rows' debit and credit columns; a payload with no recognisable rows
    yields ``None`` totals (unknown), never a fabricated equality."""
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    rows: list[Any] = []
    if isinstance(report, list):
        rows = report
    elif isinstance(report, dict):
        items = report.get("Items")
        if isinstance(items, list):
            rows = items
        elif "TotalDebit" in report or "TotalCredit" in report:
            return TrialBalanceTotals(
                total_debit=_decimal(report.get("TotalDebit")),
                total_credit=_decimal(report.get("TotalCredit")),
            )
    if not rows:
        return TrialBalanceTotals(total_debit=None, total_credit=None)
    seen = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        debit = _decimal(row.get("Debit"))
        credit = _decimal(row.get("Credit"))
        if debit is None and credit is None:
            continue
        seen = True
        total_debit += debit or Decimal("0")
        total_credit += credit or Decimal("0")
    if not seen:
        return TrialBalanceTotals(total_debit=None, total_credit=None)
    return TrialBalanceTotals(total_debit=total_debit, total_credit=total_credit)


# --- reconciliation ----------------------------------------------------------


def build_reconciliation(
    *,
    results: list[ResourceResult],
    trial_balance: TrialBalanceTotals,
    is_demo_company: bool,
) -> ReconciliationProof:
    """Builds the reconciliation proof for a sync run. ``balanced`` is true
    only when every resource's stored count equals the provider's count *and*
    the trial balance (when present) balances. An unbalanced trial balance
    fails the proof (``balanced: false``) — the run is recorded, not hidden,
    and the imbalance (debit vs credit) is carried in the proof."""
    per_resource: dict[str, dict[str, object]] = {}
    counts_match = True
    for result in results:
        per_resource[result.resource.value] = {
            "provider_count": result.provider_count,
            "stored_count": result.stored_count,
            "imported_transactions": result.imported_transactions,
            "skipped_already_imported": result.skipped_already_imported,
            "error": result.error,
        }
        if result.error is not None or result.provider_count != result.stored_count:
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


def provider_id_key(provider: Provider, resource: SyncResource) -> str | None:
    """The id field a provider record carries for a resource (``None`` for
    the trial balance, which has the fixed id ``trial-balance``)."""
    if provider is Provider.QUICKBOOKS:
        return {
            "contacts": "Id",
            "invoices": "Id",
            "bills": "Id",
            "accounts": "Id",
            "bank_transactions": "Id",
        }.get(resource.value)
    return {
        "contacts": "UID",
        "invoices": "UID",
        "bills": "UID",
        "accounts": "UID",
        "bank_transactions": "UID",
    }.get(resource.value)
