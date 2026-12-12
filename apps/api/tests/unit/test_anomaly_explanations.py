"""Unit tests for Wave 8 anomaly explanations — pure builder + service, no database.

The core property under test is faithfulness (research report Q2g): every
driver in an explanation comes from the engine (rule engine / ML ensemble /
ledger facts), and :func:`validate_verbalisation` rejects any text that
cites a driver the engine did not produce. The ACFE cross-check asserts the
risk module's cost-of-waiting figure agrees with the Wave 2 monitoring
module's — the two are duplicated deliberately (import-linter forbids a
cross-context import), so this test is what keeps them from drifting apart.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from auditmind_api.risk.application.anomaly_explanations import (
    ACFE_COST_OF_WAITING_LABEL,
    ACFE_MEDIAN_MONTHLY_LOSS_USD,
    build_anomaly_explanation,
    cost_of_waiting_for_anomaly,
    validate_verbalisation,
    verbalise_explanation,
)
from auditmind_api.risk.application.ml_explanations import build_vendor_contexts
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    MlFeatureReason,
    Transaction,
)
from auditmind_api.shared.errors import NotFoundError
from auditmind_api.xero_sync.domain.monitoring import (
    ACFE_MEDIAN_MONTHLY_LOSS_USD as MONITORING_MONTHLY_LOSS,
)
from auditmind_api.xero_sync.domain.monitoring import (
    COST_OF_WAITING_LABEL as MONITORING_LABEL,
)
from tests.unit.test_risk_service import (
    FakeAnomalyRepository,
    FakeAuditTrailRecorder,
    FakeRiskScoreRepository,
    FakeTransactionRepository,
    FakeVendorCentralitySource,
)

_SAMPLE_DIR = Path(__file__).resolve().parents[4] / "sample-data"


def _txn(
    *,
    txn_id: str,
    amount: str,
    txn_date: date,
    vendor: str = "Acme",
    engagement_id: str = "eng-1",
) -> Transaction:
    return Transaction(
        id=txn_id,
        engagement_id=engagement_id,
        source_system="manual_import",
        amount=Decimal(amount),
        currency="USD",
        transaction_date=txn_date,
        raw_payload={"vendor_name": vendor},
        created_by="user-1",
        created_at=datetime.now(UTC),
    )


def _anomaly(
    *,
    anomaly_id: str = "anom-1",
    anomaly_type: AnomalyType = AnomalyType.DUPLICATE_PAYMENT,
    severity: AnomalySeverity = AnomalySeverity.HIGH,
    transaction_id: str | None = "txn-flagged",
    details: dict | None = None,
    detected_at: datetime | None = None,
) -> Anomaly:
    return Anomaly(
        id=anomaly_id,
        engagement_id="eng-1",
        anomaly_type=anomaly_type,
        severity=severity,
        status=AnomalyStatus.OPEN,
        detected_at=detected_at or datetime(2026, 12, 3, tzinfo=UTC),
        transaction_id=transaction_id,
        details=details or {},
    )


def _population() -> list[Transaction]:
    """Five Acme payments: four ordinary, one flagged at $6,200 — median
    $1,050, so the flagged payment is 5.9× the vendor median."""
    return [
        _txn(txn_id="txn-1", amount="1000", txn_date=date(2026, 9, 2)),
        _txn(txn_id="txn-2", amount="1100", txn_date=date(2026, 9, 9)),
        _txn(txn_id="txn-3", amount="900", txn_date=date(2026, 9, 16)),
        _txn(txn_id="txn-4", amount="1050", txn_date=date(2026, 9, 23)),
        # 2026-11-29 is a Sunday, 1 day before period end.
        _txn(txn_id="txn-flagged", amount="6200", txn_date=date(2026, 11, 29)),
    ]


def _build(
    *,
    anomaly: Anomaly,
    population: list[Transaction] | None = None,
    ml_reasons: tuple[MlFeatureReason, ...] = (),
) -> object:
    txns = population if population is not None else _population()
    flagged = next((t for t in txns if t.id == anomaly.transaction_id), None)
    contexts = build_vendor_contexts(txns, [])
    vendor = "acme"
    return build_anomaly_explanation(
        anomaly=anomaly,
        transaction=flagged,
        transactions=txns,
        vendor_context=contexts.get(vendor),
        ml_reasons=ml_reasons,
        risk_score=None,
        generated_at=datetime(2026, 12, 3, tzinfo=UTC),
    )


def test_duplicate_explanation_quotes_the_engine_numbers() -> None:
    anomaly = _anomaly(details={"duplicate_of_transaction_id": "txn-1", "days_apart": 2})
    explanation = _build(anomaly=anomaly)
    assert "6,200" in explanation.summary
    driver_ids = {d.driver_id for d in explanation.drivers}
    assert "duplicate_match" in driver_ids
    assert "vendor_amount_multiple" in driver_ids
    assert "weekend_posting" in driver_ids
    assert "period_end_posting" in driver_ids
    assert explanation.numbers["multiple_vs_vendor_median"] == 5.9
    assert explanation.numbers["percentile_within_vendor"] == 100.0
    assert explanation.numbers["z_score"] is not None
    assert explanation.numbers["z_score"] > 1.5
    link_ids = {link.subject_id for link in explanation.source_links}
    assert {"txn-flagged", "txn-1"} <= link_ids
    assert any("voided or credited" in c for c in explanation.counter_evidence)
    assert explanation.confidence == "high"
    assert "not higher" in explanation.confidence_note
    # Flagged 2026-11-29, detected 2026-12-03: 0 whole months → 1 charged.
    assert explanation.cost_of_waiting["months_undetected"] == 0
    assert explanation.cost_of_waiting["cost_of_waiting_usd"] == "9900"


def test_cost_of_waiting_is_months_times_acfe_monthly_loss() -> None:
    result = cost_of_waiting_for_anomaly(
        transaction_date=date(2026, 1, 15),
        detected_at=datetime(2026, 12, 3, tzinfo=UTC),
    )
    assert result["months_undetected"] == 10
    assert result["cost_of_waiting_usd"] == "99000"
    assert result["basis"] == ACFE_COST_OF_WAITING_LABEL


def test_benford_explanation_has_no_transaction_and_no_per_alert_cost() -> None:
    anomaly = _anomaly(
        anomaly_type=AnomalyType.BENFORD_DEVIATION,
        severity=AnomalySeverity.MEDIUM,
        transaction_id=None,
        details={"sample_size": 1200, "mean_absolute_deviation": "0.021"},
    )
    explanation = _build(anomaly=anomaly, population=_population())
    assert "population-level" in explanation.summary
    assert explanation.transaction_id is None
    assert explanation.source_links == ()
    assert explanation.cost_of_waiting["months_undetected"] is None
    assert explanation.cost_of_waiting["cost_of_waiting_usd"] is None
    assert "population-level" in str(explanation.cost_of_waiting["basis"])
    assert any(d.driver_id == "benford_deviation" for d in explanation.drivers)


def test_ml_reasons_become_drivers_verbatim() -> None:
    anomaly = _anomaly(details={"duplicate_of_transaction_id": "txn-1"})
    reason = MlFeatureReason(
        rank=1,
        feature="shared_bank_account",
        text="bank account shared with J. Alvarez",
        evidence={"shared_with": ["J. Alvarez"]},
    )
    explanation = _build(anomaly=anomaly, ml_reasons=(reason,))
    driver = next(d for d in explanation.drivers if d.driver_id == "shared_bank_account")
    assert driver.text == "bank account shared with J. Alvarez"
    assert driver.evidence == {"shared_with": ["J. Alvarez"]}


def test_verbalisation_citing_an_unproduced_driver_is_a_defect() -> None:
    anomaly = _anomaly(details={"duplicate_of_transaction_id": "txn-1"})
    explanation = _build(anomaly=anomaly)
    allowed = {d.driver_id for d in explanation.drivers}

    # The deterministic verbaliser always passes: it cites only produced drivers.
    text = verbalise_explanation(explanation)
    ok, offending = validate_verbalisation(text, allowed)
    assert ok and offending == ()
    assert "[driver:duplicate_match]" in text

    # An LLM-style text inventing a reason the engine never produced fails.
    invented = (
        "This payment is suspicious because the vendor is a shell company "
        "[driver:shell_company] and the amount is 5.9× the median "
        "[driver:vendor_amount_multiple]."
    )
    ok, offending = validate_verbalisation(invented, allowed)
    assert ok is False
    assert offending == ("shell_company",)

    # No citations at all passes — it claims no drivers.
    ok, _ = validate_verbalisation("This payment looks unusual.", allowed)
    assert ok is True


def test_acfe_figures_agree_with_the_wave2_monitoring_module() -> None:
    assert ACFE_MEDIAN_MONTHLY_LOSS_USD == MONITORING_MONTHLY_LOSS
    assert ACFE_COST_OF_WAITING_LABEL == MONITORING_LABEL


# --------------------------------------------------------------- service


def _make_service() -> RiskService:
    return RiskService(
        transaction_repository=FakeTransactionRepository(),
        anomaly_repository=FakeAnomalyRepository(),
        audit_recorder=FakeAuditTrailRecorder(),
        risk_score_repository=FakeRiskScoreRepository(),
        vendor_centrality_source=FakeVendorCentralitySource(),
    )


async def test_service_explanation_over_sample_data() -> None:
    service = _make_service()
    rows = json.loads((_SAMPLE_DIR / "transactions.json").read_text())["transactions"]
    records = [
        {
            "amount": Decimal(str(row["amount"])),
            "currency": row.get("currency", "USD"),
            "source_system": row["source_system"],
            "transaction_date": date.fromisoformat(row["transaction_date"]),
            "raw_payload": row,
        }
        for row in rows
    ]
    await service.import_transactions(engagement_id="eng-1", records=records, created_by="user-1")
    anomalies = await service.scan_for_anomalies(engagement_id="eng-1")
    assert anomalies, "sample data should raise at least one anomaly"
    target = next(
        (a for a in anomalies if a.anomaly_type is AnomalyType.DUPLICATE_PAYMENT),
        anomalies[0],
    )

    explanation = await service.anomaly_explanation(target.id, engagement_id="eng-1")

    assert explanation.anomaly_id == target.id
    assert explanation.drivers, "an explanation always names at least one driver"
    allowed = {d.driver_id for d in explanation.drivers}
    ok, offending = validate_verbalisation(verbalise_explanation(explanation), allowed)
    assert ok and offending == ()
    assert explanation.counter_evidence
    assert explanation.confidence in ("low", "medium", "high")
    assert "not higher" in explanation.confidence_note
    assert explanation.cost_of_waiting["basis"] == ACFE_COST_OF_WAITING_LABEL


async def test_service_explanation_rejects_unknown_and_foreign_anomalies() -> None:
    service = _make_service()
    with pytest.raises(NotFoundError):
        await service.anomaly_explanation(str(uuid.uuid4()), engagement_id="eng-1")
    foreign = _anomaly(anomaly_id="anom-foreign")
    foreign = Anomaly(
        id=foreign.id,
        engagement_id="eng-2",
        anomaly_type=foreign.anomaly_type,
        severity=foreign.severity,
        status=foreign.status,
        detected_at=foreign.detected_at,
        transaction_id=foreign.transaction_id,
        details=foreign.details,
    )
    # Seed the foreign anomaly directly through the service's repository.
    await service._anomalies.bulk_create([foreign])  # noqa: SLF001 — test seam
    with pytest.raises(NotFoundError):
        await service.anomaly_explanation(foreign.id, engagement_id="eng-1")
