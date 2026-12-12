"""CSV/Excel transaction file import — the working AP ingestion path (Phase 1, item 9).

A file of AP transactions (CSV or XLSX) is parsed, validated column-by-column,
mapped onto the existing ``Transaction`` model, and imported through the same
``RiskService.import_transactions`` path the JSON endpoint uses — so the same
data-quality checks, the same persisted DQ report, and the same audit trail
apply. Differences from the JSON path, all deliberate:

- **Per-row rejection, not whole-batch rejection.** A file with 1,000 rows and
  3 bad ones imports 997 rows and reports the 3 rejected rows with reasons —
  an auditor can fix the file and re-import the rejected rows, instead of
  losing the whole batch to one typo. (The JSON path keeps its all-or-nothing
  semantics; that contract is unchanged.)
- **Dedupe against what is already in the engagement.** A row whose
  (vendor, invoice number, amount, date) already exists is rejected as a
  duplicate — re-importing the same export twice is a no-op for the rows
  already present, not a doubling of the population the rule engine scores.
  Within-batch duplicates are still imported (the DQ check warns, and the
  duplicate-payment rule is meant to see them); only duplicates *of existing
  rows* are rejected here.
- **XLSX via openpyxl, CSV via the stdlib.** No other formats: ``.xls`` (the
  legacy binary format) is rejected with a clear message — convert it to
  ``.xlsx`` first.

Required columns (case-insensitive, common aliases accepted): ``vendor``,
``invoice_no``, ``date``, ``amount``, ``bank_account``. Optional: ``currency``
(default ``USD``), ``description``. The original row is preserved verbatim in
``raw_payload`` (including ``vendor_name``, ``invoice_number`` and
``bank_account``), so the rule engine and the knowledge graph read the same
fields they read from any other import.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from auditmind_api.risk.application.exceptions import TransactionFileImportError
from auditmind_api.shared.errors import ValidationError

#: Required columns: canonical name -> accepted header spellings (normalised:
#: lower-cased, stripped, spaces/hyphens collapsed to underscores).
_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "vendor": ("vendor", "vendor_name", "supplier", "supplier_name"),
    "invoice_number": ("invoice_no", "invoice_number", "invoice_no_", "inv_no", "invoice"),
    "transaction_date": ("date", "transaction_date", "invoice_date", "payment_date"),
    "amount": ("amount", "total", "total_due", "amount_due"),
    "bank_account": ("bank_account", "bank_acct", "account", "account_number"),
}
_OPTIONAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "currency": ("currency",),
    "description": ("description", "memo", "narration"),
}

#: Date formats tried in order — day-first first (AU convention), then the
#: long forms, then month-first as a last resort.
_DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%m/%d/%Y",
)

_SUPPORTED_SUFFIXES = (".csv", ".xlsx")


@dataclass(frozen=True)
class RejectedFileRow:
    """One row the import refused, with the 1-based data-row number (header
    is row 1, so the first data row is row 2) and the reason."""

    row_number: int
    reason: str


@dataclass(frozen=True)
class ParsedTransactionFile:
    """The parse outcome: records ready for ``import_transactions`` (typed
    values, ``raw_payload`` verbatim) plus the rows rejected at parse time."""

    records: tuple[dict[str, Any], ...]
    rejected_rows: tuple[RejectedFileRow, ...]
    total_rows: int
    source_system: str


@dataclass(frozen=True)
class TransactionFileImportResult:
    """What the caller reports back: how many rows the file held, how many
    were imported, and every rejected row with its reason."""

    filename: str
    total_rows: int
    imported_count: int
    rejected_rows: tuple[RejectedFileRow, ...]


def _normalize_header(raw: str) -> str:
    return re.sub(r"[\s\-]+", "_", raw.strip().lower()).strip("_")


def _parse_amount(raw: Any, *, row_number: int) -> Decimal:
    if isinstance(raw, bool):
        raise TransactionFileImportError(f"Row {row_number}: 'amount' must be a number.")
    if isinstance(raw, int | float | Decimal):
        return Decimal(str(raw))
    if isinstance(raw, str):
        cleaned = raw.strip().replace("$", "").replace(",", "")
        if not cleaned:
            raise TransactionFileImportError(f"Row {row_number}: 'amount' is empty.")
        try:
            return Decimal(cleaned)
        except InvalidOperation:
            raise TransactionFileImportError(
                f"Row {row_number}: 'amount' {raw!r} is not a number."
            ) from None
    raise TransactionFileImportError(
        f"Row {row_number}: 'amount' has unsupported type {type(raw).__name__}."
    )


def _parse_date(raw: Any, *, row_number: int) -> date:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        raise TransactionFileImportError(
            f"Row {row_number}: 'date' {raw!r} could not be parsed "
            f"(expected one of: YYYY-MM-DD, DD/MM/YYYY, '10 Jan 2026')."
        )
    raise TransactionFileImportError(
        f"Row {row_number}: 'date' has unsupported type {type(raw).__name__}."
    )


def _map_headers(headers: list[str]) -> dict[str, int]:
    """Maps canonical column names to their index in the header row. Raises
    ``ValidationError`` (422) naming every missing required column."""
    normalised = {_normalize_header(h): i for i, h in enumerate(headers)}
    mapping: dict[str, int] = {}
    missing: list[str] = []
    for canonical, aliases in {**_REQUIRED_COLUMNS, **_OPTIONAL_COLUMNS}.items():
        found = next((normalised[a] for a in aliases if a in normalised), None)
        if found is None:
            if canonical in _REQUIRED_COLUMNS:
                missing.append(canonical)
        else:
            mapping[canonical] = found
    if missing:
        raise ValidationError(
            "Transaction file is missing required column(s): "
            + ", ".join(missing)
            + ". Required: vendor, invoice_no, date, amount, bank_account."
        )
    return mapping


def _cell(row: list[Any], mapping: dict[str, int], canonical: str) -> Any:
    col = mapping.get(canonical)
    return row[col] if col is not None and col < len(row) else None


def _parse_rows(
    rows: list[list[Any]], mapping: dict[str, int], *, source_system: str
) -> ParsedTransactionFile:
    records: list[dict[str, Any]] = []
    rejected: list[RejectedFileRow] = []
    total_rows = 0
    for index, row in enumerate(rows):
        row_number = index + 2  # header is row 1
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in row):
            continue  # blank line — not a row at all
        total_rows += 1

        try:
            vendor = _cell(row, mapping, "vendor")
            if vendor is None or (isinstance(vendor, str) and not vendor.strip()):
                raise TransactionFileImportError(f"Row {row_number}: 'vendor' is empty.")
            invoice_number = _cell(row, mapping, "invoice_number")
            if invoice_number is None or (
                isinstance(invoice_number, str) and not invoice_number.strip()
            ):
                raise TransactionFileImportError(f"Row {row_number}: 'invoice_no' is empty.")
            bank_account = _cell(row, mapping, "bank_account")
            if bank_account is None or (isinstance(bank_account, str) and not bank_account.strip()):
                raise TransactionFileImportError(f"Row {row_number}: 'bank_account' is empty.")
            amount = _parse_amount(_cell(row, mapping, "amount"), row_number=row_number)
            txn_date = _parse_date(_cell(row, mapping, "transaction_date"), row_number=row_number)
            currency = _cell(row, mapping, "currency")
            currency = (
                str(currency).strip().upper()
                if currency is not None and str(currency).strip()
                else "USD"
            )
        except TransactionFileImportError as exc:
            rejected.append(RejectedFileRow(row_number=row_number, reason=str(exc)))
            continue

        raw_payload: dict[str, Any] = {
            "vendor_name": str(vendor).strip(),
            "invoice_number": str(invoice_number).strip(),
            "bank_account": str(bank_account).strip(),
            "amount": str(amount),
            "transaction_date": txn_date.isoformat(),
        }
        description = _cell(row, mapping, "description")
        if description is not None and str(description).strip():
            raw_payload["description"] = str(description).strip()
        records.append(
            {
                "amount": amount,
                "currency": currency,
                "source_system": source_system,
                "transaction_date": txn_date,
                "raw_payload": raw_payload,
            }
        )
    return ParsedTransactionFile(
        records=tuple(records),
        rejected_rows=tuple(rejected),
        total_rows=total_rows,
        source_system=source_system,
    )


def _parse_csv(content: bytes) -> ParsedTransactionFile:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TransactionFileImportError(f"CSV file could not be decoded as UTF-8: {exc}") from exc
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise TransactionFileImportError(f"CSV file could not be parsed: {exc}") from exc
    if not rows:
        raise ValidationError("Transaction file is empty.")
    mapping = _map_headers([str(h) for h in rows[0]])
    return _parse_rows(rows[1:], mapping, source_system="csv_import")


def _parse_xlsx(content: bytes) -> ParsedTransactionFile:
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise TransactionFileImportError(f"XLSX file could not be opened: {exc}") from exc
    sheet = workbook.active
    if sheet is None:
        raise ValidationError("Transaction file has no worksheets.")
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
    if not rows:
        raise ValidationError("Transaction file is empty.")
    mapping = _map_headers([str(h) if h is not None else "" for h in rows[0]])
    return _parse_rows(rows[1:], mapping, source_system="xlsx_import")


def parse_transaction_file(content: bytes, filename: str) -> ParsedTransactionFile:
    """Parses a CSV/XLSX AP-transaction file into typed records + rejected rows.

    Raises ``ValidationError`` (422) for an empty file, missing required
    columns, or an unsupported extension; per-row problems are reported as
    ``RejectedFileRow`` entries, never raised — one bad row must not lose the
    other 999."""
    lowered = filename.lower()
    if lowered.endswith(".csv"):
        return _parse_csv(content)
    if lowered.endswith(".xlsx"):
        return _parse_xlsx(content)
    raise ValidationError(
        f"Unsupported transaction file type for '{filename}': expected .csv or .xlsx "
        "(convert legacy .xls files to .xlsx first)."
    )


def dedupe_key_for_record(record: dict[str, Any]) -> tuple[str, str, Decimal, date]:
    """The dedupe key for one parsed record — (normalised vendor, invoice
    number, amount, date). The same key is computed for existing transactions
    in ``RiskService.import_transaction_file``."""
    payload = record["raw_payload"]
    return (
        str(payload.get("vendor_name", "")).strip().casefold(),
        str(payload.get("invoice_number", "")).strip(),
        record["amount"],
        record["transaction_date"],
    )
