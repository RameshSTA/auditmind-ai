"""The rule engine — pure functions over a list of transactions, no I/O, no framework import.
Each returns :class:`AnomalyCandidate` values; ``RiskService`` is what turns candidates into
persisted ``Anomaly`` rows, so these functions stay trivially unit-testable against plain data.

This is deliberately only the non-ML tier of the fraud-scoring ensemble: Isolation Forest,
HDBSCAN cohort clustering, and the weighted-linear risk combiner need a materially larger
transaction population and are handled separately.
"""

from __future__ import annotations

import math
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from auditmind_api.risk.domain.entities import AnomalySeverity, AnomalyType, Transaction

# Nigrini's Mean Absolute Deviation conformity bands for the first-digit Benford test (Nigrini,
# "Benford's Law: Applications for Forensic Accounting, Auditing, and Fraud Detection", 2012) —
# an established forensic-accounting standard, not an arbitrary threshold invented for this
# codebase.
_MAD_NONCONFORMITY = Decimal("0.015")
_MAD_MARGINAL = Decimal("0.012")

# Nigrini's own guidance favors much larger samples (300+) for a reliable first-digit test; this
# accepts a lower floor for a first pass over what a single audit engagement plausibly has on
# hand early on, at the cost of more false positives/negatives on small populations — a
# documented simplification, not a claim of forensic rigor at n=50.
_BENFORD_MINIMUM_SAMPLE_SIZE = 50

_ROUND_DOLLAR_MULTIPLE = Decimal("1000")
_ROUND_DOLLAR_MINIMUM = Decimal("1000")

# Split-payment window: payments to one vendor inside this many days that are individually
# below the structuring threshold but sum to or above it. Fourteen days catches a split spread
# over two weeks of approvals; on its own that would flag ordinary recurring spend, so the rule
# also requires the payments to be of similar size (see _SPLIT_MAX_AMOUNT_RATIO). Measured on
# the benchmark in docs/engineering/RULE_BENCHMARK.md.
_SPLIT_WINDOW_DAYS = 14

# A deliberate split cuts one amount into near-equal parts. Payments whose largest/smallest
# ratio is above this are treated as unrelated invoices.
_SPLIT_MAX_AMOUNT_RATIO = Decimal("1.25")

# Duplicate payments: a re-keyed invoice often differs by cents, and the vendor is often
# entered once with a legal suffix and once without.
_DUPLICATE_AMOUNT_TOLERANCE = Decimal("1.00")
_LEGAL_SUFFIXES = frozenset(
    {"pty", "ltd", "limited", "inc", "incorporated", "llc", "corp", "corporation", "co", "plc"}
)


@dataclass(frozen=True)
class EmployeeRecord:
    """One row of the employee roster the vendor-employee match rule compares against —
    name plus bank account. The roster comes from the client's HR export (or, for the
    demo engagement, ``sample-data/employee-roster.json``); the rule never invents a
    roster. Bank accounts are compared case- and whitespace-insensitively, and only
    the last four characters are ever written into an anomaly's details — a full
    account number is PII that does not belong in a flag."""

    name: str
    bank_account: str


@dataclass(frozen=True)
class AnomalyCandidate:
    anomaly_type: AnomalyType
    severity: AnomalySeverity
    transaction_id: str | None
    details: dict[str, Any] = field(default_factory=dict)


def _leading_digit(amount: Decimal) -> int | None:
    magnitude = abs(amount)
    if magnitude == 0:
        return None
    digits = format(magnitude.normalize(), "f").lstrip("0.")
    for ch in digits:
        if ch.isdigit() and ch != "0":
            return int(ch)
    return None


def detect_benford_deviation(
    transactions: list[Transaction], *, minimum_sample_size: int = _BENFORD_MINIMUM_SAMPLE_SIZE
) -> AnomalyCandidate | None:
    """Population-level check: does this engagement's transaction amounts' leading-digit
    distribution conform to Benford's Law? A significant deviation is characteristic of fabricated
    or manually adjusted figures — real transaction data drawn from many independent processes
    tends to follow Benford's distribution; manually typed or fabricated numbers tend not to.
    """
    leading_digits = [d for t in transactions if (d := _leading_digit(t.amount)) is not None]
    if len(leading_digits) < minimum_sample_size:
        return None

    n = len(leading_digits)
    counts = Counter(leading_digits)
    mad = (
        sum(
            abs(Decimal(counts.get(d, 0)) / n - Decimal(str(math.log10(1 + 1 / d))))
            for d in range(1, 10)
        )
        / 9
    )

    if mad < _MAD_MARGINAL:
        return None

    severity = AnomalySeverity.HIGH if mad >= _MAD_NONCONFORMITY else AnomalySeverity.MEDIUM
    return AnomalyCandidate(
        anomaly_type=AnomalyType.BENFORD_DEVIATION,
        severity=severity,
        transaction_id=None,
        details={
            "sample_size": n,
            "mean_absolute_deviation": str(mad),
            "observed_distribution": {str(d): counts.get(d, 0) for d in range(1, 10)},
        },
    )


def _vendor_name(transaction: Transaction) -> str | None:
    raw_name = transaction.raw_payload.get("vendor_name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    return raw_name.strip().casefold()


def _normalized_vendor(transaction: Transaction) -> str | None:
    """Vendor name for duplicate matching: case-folded, punctuation removed, trailing legal
    suffixes (pty, ltd, inc ...) dropped. ``Acme Pty Ltd`` and ``ACME`` are the same vendor."""
    name = _vendor_name(transaction)
    if name is None:
        return None
    words = re.sub(r"[^\w\s]", " ", name).split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words) or None


def _normalized_account(raw: str) -> str:
    return re.sub(r"[^0-9a-z]", "", raw.casefold())


def detect_duplicate_payments(
    transactions: list[Transaction],
    *,
    date_proximity_days: int = 3,
    amount_tolerance: Decimal = _DUPLICATE_AMOUNT_TOLERANCE,
) -> list[AnomalyCandidate]:
    """Same vendor, near-identical amount, close in date.

    Vendor names are compared after normalisation (case, punctuation, trailing legal suffixes
    such as "Pty Ltd"), not by edit distance. Amounts match when they differ by no more than
    ``amount_tolerance`` (default $1.00), which catches an invoice re-keyed with a few cents of
    difference. Flags the later payment of each pair, pointing at the closest earlier match.
    """
    candidates: list[AnomalyCandidate] = []
    by_vendor: dict[str, list[Transaction]] = {}
    for txn in transactions:
        vendor = _normalized_vendor(txn)
        if vendor is None:
            continue
        by_vendor.setdefault(vendor, []).append(txn)

    for group in by_vendor.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda t: (t.transaction_date, t.id))
        for index, later in enumerate(ordered):
            match: Transaction | None = None
            for back in range(index - 1, -1, -1):
                earlier = ordered[back]
                days_apart = (later.transaction_date - earlier.transaction_date).days
                if days_apart > date_proximity_days:
                    break
                if abs(later.amount - earlier.amount) <= amount_tolerance:
                    match = earlier
                    break
            if match is None:
                continue
            days_apart = (later.transaction_date - match.transaction_date).days
            exact = later.amount == match.amount
            candidates.append(
                AnomalyCandidate(
                    anomaly_type=AnomalyType.DUPLICATE_PAYMENT,
                    severity=(
                        AnomalySeverity.HIGH
                        if days_apart == 0 and exact
                        else AnomalySeverity.MEDIUM
                    ),
                    transaction_id=later.id,
                    details={
                        "duplicate_of_transaction_id": match.id,
                        "amount": str(later.amount),
                        "days_apart": days_apart,
                    },
                )
            )
    return candidates


def detect_threshold_and_round_dollar(
    transactions: list[Transaction],
    *,
    structuring_threshold: Decimal = Decimal("10000"),
    structuring_floor_pct: float = 0.95,
) -> list[AnomalyCandidate]:
    """Two independent per-transaction checks:

    - **Structuring**: an amount just under an approval/reporting threshold — the classic pattern
      of splitting or sizing a payment specifically to stay under a control that would otherwise
      trigger extra scrutiny. Flagged when the amount falls in the top 5% of the threshold's range.
    - **Round-dollar**: a suspiciously round amount (an exact multiple of $1,000) — legitimate
      transactions are rarely exactly round; manually entered or fabricated figures often are.

    ``structuring_floor_pct`` is the tunable floor (0.95 = top 5%): the feedback loop may
    propose raising it to 0.98 or lowering it to 0.92, and the rule-config store holds the
    approved value — the default here is the engine default, never a per-call invention.
    """
    candidates: list[AnomalyCandidate] = []
    structuring_floor = structuring_threshold * Decimal(str(structuring_floor_pct))

    for txn in transactions:
        if structuring_floor <= txn.amount < structuring_threshold:
            candidates.append(
                AnomalyCandidate(
                    anomaly_type=AnomalyType.THRESHOLD_STRUCTURING,
                    severity=AnomalySeverity.HIGH,
                    transaction_id=txn.id,
                    details={
                        "amount": str(txn.amount),
                        "threshold": str(structuring_threshold),
                    },
                )
            )
        if txn.amount >= _ROUND_DOLLAR_MINIMUM and txn.amount % _ROUND_DOLLAR_MULTIPLE == 0:
            candidates.append(
                AnomalyCandidate(
                    anomaly_type=AnomalyType.ROUND_DOLLAR,
                    severity=AnomalySeverity.LOW,
                    transaction_id=txn.id,
                    details={"amount": str(txn.amount)},
                )
            )
    return candidates


def _bank_account(transaction: Transaction) -> str | None:
    raw = transaction.raw_payload.get("bank_account")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return _normalized_account(raw) or None


def _payload_str(transaction: Transaction, key: str) -> str | None:
    raw = transaction.raw_payload.get(key)
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip()


def detect_split_payments(
    transactions: list[Transaction],
    *,
    structuring_threshold: Decimal = Decimal("10000"),
    structuring_floor_pct: float = 0.95,
    window_days: int = _SPLIT_WINDOW_DAYS,
) -> list[AnomalyCandidate]:
    """Split (structured) payments: two or more payments to the same vendor inside
    ``window_days`` that are individually below the approval threshold — and below
    the threshold-structuring band, so a payment the structuring rule already flags
    is not double-counted here — but sum to or above the threshold.

    Flags the transaction that pushes the window's running total over the threshold
    (the later payment), with the whole window in the details. A single incidental
    pair of ordinary payments can trip this (two invoices in one week are normal),
    so this rule's false-positive rate is the highest in the engine and every flag
    needs human review — see ``rule_catalog.py``. There is no planted split scenario
    in the sample data, so its precision/recall are not measurable there.
    """
    structuring_floor = structuring_threshold * Decimal(str(structuring_floor_pct))
    candidates: list[AnomalyCandidate] = []
    by_vendor: dict[str, list[Transaction]] = {}
    for txn in transactions:
        vendor = _vendor_name(txn)
        if vendor is None:
            continue
        by_vendor.setdefault(vendor, []).append(txn)

    for group in by_vendor.values():
        ordered = sorted(group, key=lambda t: (t.transaction_date, t.id))
        # Sliding window over the date-sorted payments: O(n) per vendor instead of rescanning
        # the whole history for every payment. Monotonic deques keep the window min and max.
        window: deque[tuple[int, Transaction]] = deque()
        min_q: deque[tuple[int, Decimal]] = deque()
        max_q: deque[tuple[int, Decimal]] = deque()
        total = Decimal("0")
        for seq, txn in enumerate(ordered):
            if not (txn.amount < structuring_floor):
                continue
            while (
                window and (txn.transaction_date - window[0][1].transaction_date).days > window_days
            ):
                gone_seq, gone = window.popleft()
                total -= gone.amount
                if min_q and min_q[0][0] == gone_seq:
                    min_q.popleft()
                if max_q and max_q[0][0] == gone_seq:
                    max_q.popleft()
            window.append((seq, txn))
            total += txn.amount
            while min_q and min_q[-1][1] >= txn.amount:
                min_q.pop()
            min_q.append((seq, txn.amount))
            while max_q and max_q[-1][1] <= txn.amount:
                max_q.pop()
            max_q.append((seq, txn.amount))
            if len(window) < 2:
                continue
            similar = max_q[0][1] <= min_q[0][1] * _SPLIT_MAX_AMOUNT_RATIO
            if similar and total >= structuring_threshold:
                candidates.append(
                    AnomalyCandidate(
                        anomaly_type=AnomalyType.SPLIT_PAYMENT,
                        severity=AnomalySeverity.MEDIUM,
                        transaction_id=txn.id,
                        details={
                            "amount": str(txn.amount),
                            "threshold": str(structuring_threshold),
                            "window_days": window_days,
                            "window_transaction_ids": [t.id for _, t in window],
                            "window_total": str(total),
                        },
                    )
                )
    return candidates


def detect_vendor_employee_matches(
    transactions: list[Transaction],
    employees: list[EmployeeRecord],
    *,
    min_amount: Decimal = Decimal("0"),
) -> list[AnomalyCandidate]:
    """Vendor–employee match: a payment to a vendor whose bank account is also held
    by an employee — the classic shell-vendor / diverted-payment pattern. Matches
    on normalized bank account (trimmed, case-folded); the vendor's own name is
    never matched against employee names (a vendor legitimately named after a
    person is not a finding).

    Returns nothing when no roster is supplied — without an employee list there is
    nothing to match against, and the rule reports "no data" rather than a
    clearance. Only the account's last four characters are stored in the details.
    """
    if not employees:
        return []
    by_account: dict[str, list[EmployeeRecord]] = {}
    for employee in employees:
        account = _normalized_account(employee.bank_account)
        if account:
            by_account.setdefault(account, []).append(employee)

    candidates: list[AnomalyCandidate] = []
    for txn in transactions:
        vendor_account = _bank_account(txn)
        if vendor_account is None or vendor_account not in by_account:
            continue
        if txn.amount < min_amount:
            continue
        matched = by_account[vendor_account]
        candidates.append(
            AnomalyCandidate(
                anomaly_type=AnomalyType.VENDOR_EMPLOYEE_MATCH,
                severity=AnomalySeverity.HIGH,
                transaction_id=txn.id,
                details={
                    "amount": str(txn.amount),
                    "employee_names": [e.name for e in matched],
                    "bank_account_last4": vendor_account[-4:],
                    "vendor_name": _vendor_name(txn) or "",
                },
            )
        )
    return candidates
