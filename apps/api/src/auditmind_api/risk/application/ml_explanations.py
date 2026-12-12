"""Plain-English explanations for ML flags — the top-3 contributing features behind
one risk score, in sentences an auditor can read to a client.

Distinct from the per-*signal* explanation (``RiskService.get_risk_score_explanation``,
whose contributions sum to the score): this is per-*feature* — what about *this*
transaction looked anomalous. The features are the ones the ensemble already
computes (``features.py``'s ``TransactionFeatures``, the Isolation Forest score,
the HDBSCAN noise flag, the rule-engine severity), plus vendor-level context
built here from the same population (vendor mean / standard deviation, vendor
age, bank-account sharing). Every reason quotes the numbers it rests on in its
``evidence`` dict, so the sentence is checkable, not just plausible.

Ranking is by a fixed strength per reason family (z-score first when it is
large, shared bank accounts and self-evident newness next) — a transparent
ordering, not a model. At most three reasons are returned, and at least one:
when no single feature stands out, the single reason says exactly that, rather
than inventing a third.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from auditmind_api.risk.application.features import TransactionFeatures, normalized_vendor_name
from auditmind_api.risk.application.rules import EmployeeRecord
from auditmind_api.risk.domain.entities import (
    AnomalySeverity,
    MlFeatureReason,
    Transaction,
)

_ROUND_DOLLAR_MULTIPLE = Decimal("1000")
_ROUND_DOLLAR_MINIMUM = Decimal("1000")
_NEW_VENDOR_DAYS = 30


@dataclass(frozen=True)
class VendorContext:
    """What the population says about one vendor — the context a per-transaction
    feature needs to become a sentence ("4.2σ above *this vendor's* mean")."""

    transaction_count: int
    mean_amount: Decimal
    stddev_amount: Decimal | None
    first_payment_date: date | None
    vendor_created_date: date | None
    shared_bank_account_with: tuple[str, ...] = ()


def _bank_account(transaction: Transaction) -> str | None:
    raw = transaction.raw_payload.get("bank_account")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip().casefold()


def _payload_date(transaction: Transaction, key: str) -> date | None:
    raw = transaction.raw_payload.get(key)
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def build_vendor_contexts(
    transactions: list[Transaction], employees: list[EmployeeRecord]
) -> dict[str, VendorContext]:
    """One context per normalized vendor name in the population. The bank-account
    sharing list names the *employees* sharing the account (a vendor sharing with
    another vendor is a different, rarer pattern and is not claimed here)."""
    by_vendor: dict[str, list[Transaction]] = {}
    for txn in transactions:
        vendor = normalized_vendor_name(txn)
        if vendor is not None:
            by_vendor.setdefault(vendor, []).append(txn)

    employee_by_account: dict[str, list[str]] = {}
    for employee in employees:
        normalized_account = employee.bank_account.strip().casefold()
        if normalized_account:
            employee_by_account.setdefault(normalized_account, []).append(employee.name)

    contexts: dict[str, VendorContext] = {}
    for vendor, group in by_vendor.items():
        amounts = [t.amount for t in group]
        mean = sum(amounts, start=Decimal("0")) / len(amounts)
        stddev: Decimal | None = None
        if len(amounts) >= 2:
            stddev = Decimal(str(statistics.pstdev([float(a) for a in amounts])))
        first_payment = min(t.transaction_date for t in group)
        created = _payload_date(group[0], "vendor_created_date")
        if created is None:
            for txn in group:
                created = _payload_date(txn, "vendor_created_date")
                if created is not None:
                    break
        shared: list[str] = []
        seen_accounts: set[str] = set()
        for txn in group:
            account = _bank_account(txn)
            if account is None or account in seen_accounts:
                continue
            seen_accounts.add(account)
            shared.extend(employee_by_account.get(account, []))
        contexts[vendor] = VendorContext(
            transaction_count=len(group),
            mean_amount=mean,
            stddev_amount=stddev,
            first_payment_date=first_payment,
            vendor_created_date=created,
            shared_bank_account_with=tuple(sorted(set(shared))),
        )
    return contexts


def explain_ml_flag(
    *,
    transaction: Transaction,
    features: TransactionFeatures | None,
    isolation_forest_score: float | None,
    hdbscan_is_noise: bool | None,
    rule_severity: AnomalySeverity | None,
    vendor_context: VendorContext | None,
    structuring_threshold: Decimal = Decimal("10000"),
) -> tuple[MlFeatureReason, ...]:
    """Ranks the candidate reasons for one transaction's flag and returns the
    top three (or fewer, when fewer stand out — never padded with filler)."""
    candidates: list[tuple[float, str, str, dict[str, object]]] = []
    amount = transaction.amount
    vendor_name = normalized_vendor_name(transaction) or "this vendor"

    if vendor_context is not None:
        if (
            vendor_context.stddev_amount is not None
            and vendor_context.stddev_amount > 0
            and vendor_context.transaction_count >= 3
        ):
            z = float((amount - vendor_context.mean_amount) / vendor_context.stddev_amount)
            if abs(z) >= 1.5:
                direction = "above" if z > 0 else "below"
                candidates.append(
                    (
                        min(abs(z) / 5.0, 1.0),
                        "vendor_amount_zscore",
                        f"amount ${amount:,.2f} is {abs(z):.1f}σ {direction} "
                        f"{vendor_name}'s mean of "
                        f"${vendor_context.mean_amount:,.2f} "
                        f"(n={vendor_context.transaction_count})",
                        {
                            "amount": str(amount),
                            "vendor_mean": str(vendor_context.mean_amount),
                            "z_score": round(z, 2),
                            "vendor_transaction_count": vendor_context.transaction_count,
                        },
                    )
                )
        if vendor_context.shared_bank_account_with:
            names = ", ".join(vendor_context.shared_bank_account_with)
            candidates.append(
                (
                    0.9,
                    "shared_bank_account",
                    f"bank account shared with {names}",
                    {
                        "shared_with": list(vendor_context.shared_bank_account_with),
                    },
                )
            )
        if (
            vendor_context.vendor_created_date is not None
            and vendor_context.first_payment_date is not None
        ):
            age_days = (vendor_context.first_payment_date - vendor_context.vendor_created_date).days
            if 0 <= age_days <= _NEW_VENDOR_DAYS:
                candidates.append(
                    (
                        0.8,
                        "vendor_newness",
                        f"vendor created {age_days} days before first payment",
                        {
                            "vendor_created_date": vendor_context.vendor_created_date.isoformat(),
                            "first_payment_date": vendor_context.first_payment_date.isoformat(),
                            "age_days": age_days,
                        },
                    )
                )
        elif vendor_context.transaction_count == 1:
            candidates.append(
                (
                    0.6,
                    "vendor_newness",
                    "only payment to this vendor in the engagement",
                    {"vendor_transaction_count": 1},
                )
            )

    if features is not None:
        if features.is_round_dollar:
            candidates.append(
                (
                    0.5,
                    "round_dollar",
                    f"exact round-dollar amount ${amount:,.2f}",
                    {"amount": str(amount)},
                )
            )
        if features.is_near_threshold:
            candidates.append(
                (
                    0.65,
                    "near_threshold",
                    f"amount sits just under the ${structuring_threshold:,.0f} "
                    "approval threshold",
                    {
                        "amount": str(amount),
                        "threshold": str(structuring_threshold),
                    },
                )
            )
        if features.deviation_from_vendor_average >= 0.5:
            candidates.append(
                (
                    0.55,
                    "deviation_from_vendor_average",
                    "amount deviates "
                    f"{features.deviation_from_vendor_average:.0%} from this vendor's "
                    "other payments",
                    {
                        "deviation": round(features.deviation_from_vendor_average, 2),
                    },
                )
            )

    if isolation_forest_score is not None and isolation_forest_score >= 50:
        candidates.append(
            (
                0.7 * isolation_forest_score / 100.0,
                "isolation_forest_outlier",
                "multivariate outlier score "
                f"{isolation_forest_score:.0f}/100 — unlike the engagement's typical "
                "transactions across amount, timing and vendor pattern",
                {"isolation_forest_score": round(isolation_forest_score, 1)},
            )
        )
    if hdbscan_is_noise:
        candidates.append(
            (
                0.55,
                "hdbscan_noise",
                "does not fit any cohort of similar transactions",
                {"hdbscan_is_noise": True},
            )
        )
    if rule_severity is not None:
        severity_strength = {
            AnomalySeverity.CRITICAL: 0.9,
            AnomalySeverity.HIGH: 0.7,
            AnomalySeverity.MEDIUM: 0.5,
            AnomalySeverity.LOW: 0.3,
        }[rule_severity]
        candidates.append(
            (
                severity_strength,
                "rule_engine_severity",
                f"rule engine flagged this as {rule_severity.value.upper()}",
                {"rule_severity": rule_severity.value},
            )
        )

    ranked = sorted(candidates, key=lambda c: (-c[0], c[1]))[:3]
    if not ranked:
        return (
            MlFeatureReason(
                rank=1,
                feature="combined_signals",
                text=(
                    "no single feature stands out — the score comes from the "
                    "combination of weak signals, not one strong one"
                ),
                evidence={},
            ),
        )
    return tuple(
        MlFeatureReason(rank=index + 1, feature=feature, text=text, evidence=evidence)
        for index, (_, feature, text, evidence) in enumerate(ranked)
    )
