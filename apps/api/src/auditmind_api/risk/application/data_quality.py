"""Data-quality checks for transaction import — pure functions, no I/O.

Runs over the raw record dicts ``RiskService.import_transactions`` receives, *before* any
row is persisted, so a bad batch fails atomically with a per-record report instead of
crashing halfway through with a ``KeyError`` (or silently persisting rows the rule engine
and ML ensemble cannot meaningfully score).

Two severities, and the line between them is deliberate:

- **error** — the record cannot be safely persisted as a ``Transaction`` at all (a required
  field is missing, a value has the wrong type, the amount is not a finite number, the
  currency is not a 3-letter code, ``raw_payload`` is not a mapping). Errors block the whole
  import; nothing is written.
- **warning** — the record is persistable but suspicious, and the auditor (or the rule
  engine) should see it: a non-positive amount, a future-dated transaction, a duplicate of
  an earlier record in the same batch, a float amount (binary-float precision loss), an
  empty ``raw_payload``, or a missing vendor name. Warnings never block an import — a
  duplicate payment is precisely the signal the duplicate-payment rule exists to detect,
  so rejecting it at import would hide the fraud the platform is meant to surface.

What this does *not* do: it does not parse strings into dates or amounts (that is the
interface layer's job — see ``risk/interface/schemas.py``), it does not check records
against rows already in the database (batch scope only), and it does not validate the
currency against an ISO 4217 list — only its 3-uppercase-letter shape.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class DataQualityIssue:
    """One problem found in one record of an import batch."""

    record_index: int
    field: str
    code: str
    severity: Severity
    message: str


@dataclass(frozen=True)
class DataQualityReport:
    """The outcome of checking one import batch."""

    total_records: int
    issues: tuple[DataQualityIssue, ...] = ()

    @property
    def errors(self) -> tuple[DataQualityIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")

    @property
    def warnings(self) -> tuple[DataQualityIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "warning")

    @property
    def is_valid(self) -> bool:
        """True when nothing blocks the import — warnings alone never block it."""
        return len(self.errors) == 0

    @property
    def invalid_record_indices(self) -> tuple[int, ...]:
        """Indices of records carrying at least one error, in first-seen order."""
        seen: list[int] = []
        for issue in self.errors:
            if issue.record_index not in seen:
                seen.append(issue.record_index)
        return tuple(seen)

    def issues_for_record(self, record_index: int) -> tuple[DataQualityIssue, ...]:
        return tuple(i for i in self.issues if i.record_index == record_index)

    def summary(self) -> str:
        return (
            f"{self.total_records} record(s) checked: "
            f"{len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        )


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _vendor_name(raw_payload: Mapping[str, Any] | None) -> str | None:
    if not isinstance(raw_payload, Mapping):
        return None
    name = raw_payload.get("vendor_name")
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip().casefold()


def check_transaction_records(
    records: Sequence[Mapping[str, Any]], *, today: date | None = None
) -> DataQualityReport:
    """Checks a batch of raw transaction records and returns a per-record report.

    ``today`` is injectable so the future-date check is deterministic in tests; it
    defaults to the current date. Accepts any mapping sequence — the caller keeps the
    original dicts; this function never mutates or coerces them.
    """
    reference_date = today or date.today()
    issues: list[DataQualityIssue] = []

    if len(records) == 0:
        issues.append(
            DataQualityIssue(
                record_index=-1,
                field="records",
                code="empty_batch",
                severity="error",
                message="Import batch is empty: at least one transaction record is required.",
            )
        )
        return DataQualityReport(total_records=0, issues=tuple(issues))

    seen_keys: dict[tuple[str, Decimal, date, str], int] = {}

    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="record",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} is not a mapping (got "
                    f"{type(record).__name__}); each record must be a dict of fields.",
                )
            )
            continue

        # --- amount ---
        amount: Decimal | None = None
        if "amount" not in record or record["amount"] is None:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="amount",
                    code="missing_field",
                    severity="error",
                    message=f"Record {index} is missing required field 'amount'.",
                )
            )
        elif isinstance(record["amount"], bool):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="amount",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} has a boolean 'amount'; amount must be a number.",
                )
            )
        elif isinstance(record["amount"], Decimal):
            if not record["amount"].is_finite():
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="amount",
                        code="invalid_amount",
                        severity="error",
                        message=f"Record {index} has a non-finite 'amount' "
                        f"({record['amount']}); amount must be a finite number.",
                    )
                )
            else:
                amount = record["amount"]
        elif isinstance(record["amount"], int):
            amount = Decimal(record["amount"])
        elif isinstance(record["amount"], float):
            if not math.isfinite(record["amount"]):
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="amount",
                        code="invalid_amount",
                        severity="error",
                        message=f"Record {index} has a non-finite 'amount'; "
                        "amount must be a finite number.",
                    )
                )
            else:
                amount = Decimal(str(record["amount"]))
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="amount",
                        code="float_amount",
                        severity="warning",
                        message=f"Record {index} 'amount' is a binary float; "
                        "prefer Decimal to avoid precision loss.",
                    )
                )
        else:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="amount",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} 'amount' has type "
                    f"{type(record['amount']).__name__}; amount must be a Decimal, "
                    "int, or float (string parsing is the interface layer's job).",
                )
            )
        if amount is not None and amount <= 0:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="amount",
                    code="non_positive_amount",
                    severity="warning",
                    message=f"Record {index} 'amount' is {amount}; payment amounts "
                    "are expected to be positive (credits/refunds need review).",
                )
            )

        # --- currency: 3-uppercase-letter shape (not an ISO 4217 list) ---
        if "currency" not in record or _is_blank(record["currency"]):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="currency",
                    code="missing_field",
                    severity="error",
                    message=f"Record {index} is missing required field 'currency'.",
                )
            )
        elif not isinstance(record["currency"], str):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="currency",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} 'currency' must be a string.",
                )
            )
        elif (
            len(record["currency"]) != 3
            or not record["currency"].isalpha()
            or record["currency"] != record["currency"].upper()
        ):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="currency",
                    code="invalid_currency",
                    severity="error",
                    message=f"Record {index} 'currency' is "
                    f"{record['currency']!r}; expected a 3-letter uppercase code "
                    "such as 'USD'.",
                )
            )

        # --- source_system ---
        if "source_system" not in record or _is_blank(record["source_system"]):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="source_system",
                    code="missing_field",
                    severity="error",
                    message=f"Record {index} is missing required field 'source_system'.",
                )
            )
        elif not isinstance(record["source_system"], str):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="source_system",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} 'source_system' must be a string.",
                )
            )

        # --- transaction_date ---
        txn_date: date | None = None
        if "transaction_date" not in record or record["transaction_date"] is None:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="transaction_date",
                    code="missing_field",
                    severity="error",
                    message=f"Record {index} is missing required field 'transaction_date'.",
                )
            )
        elif isinstance(record["transaction_date"], datetime):
            txn_date = record["transaction_date"].date()
        elif isinstance(record["transaction_date"], date):
            txn_date = record["transaction_date"]
        else:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="transaction_date",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} 'transaction_date' has type "
                    f"{type(record['transaction_date']).__name__}; expected a date "
                    "(string parsing is the interface layer's job).",
                )
            )
        if txn_date is not None and txn_date > reference_date:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="transaction_date",
                    code="future_date",
                    severity="warning",
                    message=f"Record {index} 'transaction_date' ({txn_date}) is in "
                    "the future; post-dated or mis-keyed dates need review.",
                )
            )

        # --- raw_payload ---
        raw_payload = record.get("raw_payload")
        if "raw_payload" not in record or raw_payload is None:
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="raw_payload",
                    code="missing_field",
                    severity="error",
                    message=f"Record {index} is missing required field 'raw_payload'.",
                )
            )
        elif not isinstance(raw_payload, Mapping):
            issues.append(
                DataQualityIssue(
                    record_index=index,
                    field="raw_payload",
                    code="invalid_type",
                    severity="error",
                    message=f"Record {index} 'raw_payload' must be a mapping preserving "
                    "the original ERP record.",
                )
            )
        else:
            if len(raw_payload) == 0:
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="raw_payload",
                        code="empty_raw_payload",
                        severity="warning",
                        message=f"Record {index} 'raw_payload' is empty; the original "
                        "ERP record is not preserved for evidentiary traceability.",
                    )
                )
            if _vendor_name(raw_payload) is None:
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="raw_payload.vendor_name",
                        code="missing_vendor_name",
                        severity="warning",
                        message=f"Record {index} has no vendor name in 'raw_payload'; "
                        "vendor-dependent checks (duplicate payments, graph "
                        "centrality) skip this record.",
                    )
                )

        # --- duplicate within this batch (warning, never an error — see module docstring) ---
        source_system = record.get("source_system")
        if (
            amount is not None
            and txn_date is not None
            and isinstance(source_system, str)
            and source_system.strip()
        ):
            key = (
                source_system.strip().casefold(),
                amount,
                txn_date,
                _vendor_name(raw_payload if isinstance(raw_payload, Mapping) else None) or "",
            )
            if key in seen_keys:
                issues.append(
                    DataQualityIssue(
                        record_index=index,
                        field="record",
                        code="duplicate_record",
                        severity="warning",
                        message=f"Record {index} duplicates record {seen_keys[key]} in "
                        "this batch (same source system, amount, date, and vendor); "
                        "imported anyway so the duplicate-payment rule can flag it.",
                    )
                )
            else:
                seen_keys[key] = index

    return DataQualityReport(total_records=len(records), issues=tuple(issues))
