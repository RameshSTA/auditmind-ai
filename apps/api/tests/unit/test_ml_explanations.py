"""Unit tests for ML flag explanations — top-3 plain-English features."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from auditmind_api.risk.application.features import TransactionFeatures
from auditmind_api.risk.application.ml_explanations import (
    VendorContext,
    build_vendor_contexts,
    explain_ml_flag,
)
from auditmind_api.risk.application.rules import EmployeeRecord
from auditmind_api.risk.domain.entities import AnomalySeverity, Transaction


def _txn(
    *, amount: str, vendor: str = "acme", payload: dict[str, object] | None = None
) -> Transaction:
    raw: dict[str, object] = {"vendor_name": vendor}
    if payload:
        raw.update(payload)
    return Transaction(
        id=str(uuid.uuid4()),
        engagement_id="eng-1",
        source_system="test",
        amount=Decimal(amount),
        currency="USD",
        transaction_date=date(2026, 1, 5),
        raw_payload=raw,
        created_by="user-1",
        created_at=datetime.now(UTC),
    )


def _features(*, transaction_id: str, deviation: float = 0.0) -> TransactionFeatures:
    return TransactionFeatures(
        transaction_id=transaction_id,
        normalized_amount=0.5,
        is_round_dollar=0.0,
        is_near_threshold=0.0,
        day_of_month_fraction=0.1,
        deviation_from_vendor_average=deviation,
    )


def test_explanation_leads_with_vendor_zscore() -> None:
    transaction = _txn(amount="12480.00")
    context = VendorContext(
        transaction_count=12,
        mean_amount=Decimal("1000"),
        stddev_amount=Decimal("500"),
        first_payment_date=date(2026, 1, 1),
        vendor_created_date=None,
    )

    reasons = explain_ml_flag(
        transaction=transaction,
        features=_features(transaction_id=transaction.id),
        isolation_forest_score=None,
        hdbscan_is_noise=None,
        rule_severity=None,
        vendor_context=context,
    )

    assert reasons[0].feature == "vendor_amount_zscore"
    assert "22.96" in reasons[0].text or "23.0" in reasons[0].text
    assert reasons[0].evidence["vendor_transaction_count"] == 12


def test_explanation_names_shared_bank_account_and_newness() -> None:
    transaction = _txn(
        amount="12480.00",
        payload={
            "bank_account": "AU-062-001-48392017",
            "vendor_created_date": "2025-12-30",
        },
    )
    context = VendorContext(
        transaction_count=1,
        mean_amount=Decimal("12480"),
        stddev_amount=None,
        first_payment_date=date(2026, 1, 5),
        vendor_created_date=date(2025, 12, 30),
        shared_bank_account_with=("J. Alvarez",),
    )

    reasons = explain_ml_flag(
        transaction=transaction,
        features=_features(transaction_id=transaction.id),
        isolation_forest_score=None,
        hdbscan_is_noise=None,
        rule_severity=None,
        vendor_context=context,
    )

    texts = [r.text for r in reasons]
    assert any("bank account shared with J. Alvarez" in t for t in texts)
    assert any("vendor created 6 days before first payment" in t for t in texts)
    assert len(reasons) <= 3


def test_explanation_returns_honest_fallback_when_nothing_stands_out() -> None:
    transaction = _txn(amount="500.00")

    reasons = explain_ml_flag(
        transaction=transaction,
        features=_features(transaction_id=transaction.id),
        isolation_forest_score=10.0,
        hdbscan_is_noise=False,
        rule_severity=None,
        vendor_context=None,
    )

    assert len(reasons) == 1
    assert reasons[0].feature == "combined_signals"
    assert "no single feature stands out" in reasons[0].text


def test_explanation_caps_at_three_reasons() -> None:
    transaction = _txn(amount="9750.00")
    context = VendorContext(
        transaction_count=12,
        mean_amount=Decimal("1000"),
        stddev_amount=Decimal("100"),
        first_payment_date=date(2026, 1, 1),
        vendor_created_date=None,
        shared_bank_account_with=("J. Alvarez",),
    )
    features = TransactionFeatures(
        transaction_id=transaction.id,
        normalized_amount=0.9,
        is_round_dollar=0.0,
        is_near_threshold=1.0,
        day_of_month_fraction=0.1,
        deviation_from_vendor_average=0.9,
    )

    reasons = explain_ml_flag(
        transaction=transaction,
        features=features,
        isolation_forest_score=90.0,
        hdbscan_is_noise=True,
        rule_severity=AnomalySeverity.HIGH,
        vendor_context=context,
    )

    assert len(reasons) == 3
    assert [r.rank for r in reasons] == [1, 2, 3]


def test_build_vendor_contexts_finds_shared_employee_account() -> None:
    transactions = [
        _txn(amount="12480.00", payload={"bank_account": "AU-062-001-48392017"}),
        _txn(amount="500.00", vendor="other", payload={"bank_account": "AU-1"}),
    ]
    roster = [EmployeeRecord(name="J. Alvarez", bank_account="AU-062-001-48392017")]

    contexts = build_vendor_contexts(transactions, roster)

    assert contexts["acme"].shared_bank_account_with == ("J. Alvarez",)
    assert contexts["other"].shared_bank_account_with == ()
