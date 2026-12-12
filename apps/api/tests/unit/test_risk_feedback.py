"""Service-level tests for the feedback loop and ML explanations (Wave 3, item 2).

The loop's write side is approval-only: a suggestion is computed from live
dispositions, approved by a human, audit-logged, and written into the
rule-config store — thresholds never auto-adjust, and a stale value is refused.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    RiskScore,
    RuleConfig,
    Transaction,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

_SAMPLE_DIR = Path(__file__).resolve().parents[4] / "sample-data"


class FakeTransactionRepository:
    def __init__(self) -> None:
        self.transactions: dict[str, Transaction] = {}

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        for t in transactions:
            self.transactions[t.id] = t
        return transactions

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        return [t for t in self.transactions.values() if t.engagement_id == engagement_id]


class FakeAnomalyRepository:
    def __init__(self) -> None:
        self.anomalies: dict[str, Anomaly] = {}

    async def bulk_create(self, anomalies: list[Anomaly]) -> list[Anomaly]:
        for a in anomalies:
            self.anomalies[a.id] = a
        return anomalies

    async def list_for_engagement(self, engagement_id: str) -> list[Anomaly]:
        return [a for a in self.anomalies.values() if a.engagement_id == engagement_id]

    async def get(self, anomaly_id: str) -> Anomaly | None:
        return self.anomalies.get(anomaly_id)

    async def list_open_by_type_for_engagement(
        self, *, engagement_id: str, anomaly_type: AnomalyType
    ) -> list[Anomaly]:
        return [
            a
            for a in self.anomalies.values()
            if a.engagement_id == engagement_id
            and a.anomaly_type == anomaly_type
            and a.status == AnomalyStatus.OPEN
        ]

    async def update_disposition(
        self,
        *,
        anomaly_id: str,
        status: AnomalyStatus,
        reviewed_by: str,
        reviewed_at: datetime,
        disposition_reason: str | None = None,
    ) -> None:
        existing = self.anomalies[anomaly_id]
        self.anomalies[anomaly_id] = Anomaly(
            id=existing.id,
            engagement_id=existing.engagement_id,
            anomaly_type=existing.anomaly_type,
            severity=existing.severity,
            status=status,
            detected_at=existing.detected_at,
            transaction_id=existing.transaction_id,
            details=existing.details,
            reviewed_by=reviewed_by,
            reviewed_at=reviewed_at,
            disposition_reason=disposition_reason,
        )


class FakeAuditTrailRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


class FakeRiskScoreRepository:
    def __init__(self) -> None:
        self.scores: dict[str, RiskScore] = {}

    async def bulk_upsert(self, scores: list[RiskScore]) -> list[RiskScore]:
        for s in scores:
            self.scores[s.id] = s
        return scores

    async def list_for_engagement(self, engagement_id: str) -> list[RiskScore]:
        return [s for s in self.scores.values() if s.engagement_id == engagement_id]

    async def get(self, score_id: str) -> RiskScore | None:
        return self.scores.get(score_id)


class FakeVendorCentralitySource:
    async def get_vendor_transaction_counts(self, *, engagement_id: str) -> dict[str, int]:
        return {}


class FakeRuleConfigRepository:
    def __init__(self) -> None:
        self.configs: dict[str, RuleConfig] = {}

    async def get(self, rule: str) -> RuleConfig | None:
        return self.configs.get(rule)

    async def list(self) -> list[RuleConfig]:
        return list(self.configs.values())

    async def upsert(self, *, rule: str, config: dict[str, object], updated_by: str) -> RuleConfig:
        existing = self.configs.get(rule)
        merged = {**(existing.config if existing else {}), **config}
        record = RuleConfig(
            rule=rule, config=merged, updated_by=updated_by, updated_at=datetime.now(UTC)
        )
        self.configs[rule] = record
        return record


def _make_service(
    transaction_repo: FakeTransactionRepository,
    anomaly_repo: FakeAnomalyRepository,
    audit_recorder: FakeAuditTrailRecorder | None = None,
    score_repo: FakeRiskScoreRepository | None = None,
    rule_configs: FakeRuleConfigRepository | None = None,
) -> RiskService:
    return RiskService(
        transaction_repository=transaction_repo,
        anomaly_repository=anomaly_repo,
        audit_recorder=audit_recorder or FakeAuditTrailRecorder(),
        risk_score_repository=score_repo or FakeRiskScoreRepository(),
        vendor_centrality_source=FakeVendorCentralitySource(),
        rule_config_repository=rule_configs,
    )


def _sample_records() -> list[dict[str, object]]:
    rows = json.loads((_SAMPLE_DIR / "transactions.json").read_text())["transactions"]
    return [
        {
            "amount": Decimal(str(row["amount"])),
            "currency": row.get("currency", "USD"),
            "source_system": row["source_system"],
            "transaction_date": date.fromisoformat(row["transaction_date"]),
            "raw_payload": row,
        }
        for row in rows
    ]


def _structuring_anomaly() -> Anomaly:
    return Anomaly(
        id=str(uuid.uuid4()),
        engagement_id="eng-1",
        anomaly_type=AnomalyType.THRESHOLD_STRUCTURING,
        severity=AnomalySeverity.HIGH,
        status=AnomalyStatus.OPEN,
        detected_at=datetime.now(UTC),
    )


async def test_ml_explanation_for_keystone_names_shared_account_and_newness() -> None:
    transaction_repo = FakeTransactionRepository()
    anomaly_repo = FakeAnomalyRepository()
    score_repo = FakeRiskScoreRepository()
    service = _make_service(transaction_repo, anomaly_repo, score_repo=score_repo)
    imported = await service.import_transactions(
        engagement_id="eng-1", records=_sample_records(), created_by="user-1"
    )
    await service.scan_for_anomalies(engagement_id="eng-1")
    scores = await service.compute_risk_scores(engagement_id="eng-1")
    keystone_txn = next(t for t in imported if t.raw_payload.get("external_id") == "TXN-1170")
    score = next(s for s in scores if s.subject_id == keystone_txn.id)

    explanation = await service.ml_explanation(score.id, engagement_id="eng-1")

    texts = [r.text for r in explanation.reasons]
    assert any("bank account shared with J. Alvarez" in t for t in texts)
    assert any("vendor created 6 days before first payment" in t for t in texts)
    assert len(explanation.reasons) <= 3
    assert explanation.score == score.score


async def test_ml_explanation_raises_for_unknown_score() -> None:
    service = _make_service(FakeTransactionRepository(), FakeAnomalyRepository())
    with pytest.raises(NotFoundError):
        await service.ml_explanation(str(uuid.uuid4()), engagement_id="eng-1")


async def test_dismissal_without_reason_is_rejected() -> None:
    anomaly_repo = FakeAnomalyRepository()
    anomaly = _structuring_anomaly()
    anomaly_repo.anomalies[anomaly.id] = anomaly
    service = _make_service(FakeTransactionRepository(), anomaly_repo)

    with pytest.raises(ValidationError):
        await service.disposition_anomaly(
            anomaly_id=anomaly.id,
            status=AnomalyStatus.FALSE_POSITIVE,
            reviewed_by="reviewer-1",
        )


async def test_dismissal_with_reason_is_stored_and_audited() -> None:
    anomaly_repo = FakeAnomalyRepository()
    anomaly = _structuring_anomaly()
    anomaly_repo.anomalies[anomaly.id] = anomaly
    audit_recorder = FakeAuditTrailRecorder()
    service = _make_service(
        FakeTransactionRepository(), anomaly_repo, audit_recorder=audit_recorder
    )

    result = await service.disposition_anomaly(
        anomaly_id=anomaly.id,
        status=AnomalyStatus.FALSE_POSITIVE,
        reviewed_by="reviewer-1",
        reason="Legitimate amount — annual licence renewal.",
    )

    assert result.disposition_reason == "Legitimate amount — annual licence renewal."
    assert audit_recorder.events[0]["action"] == "anomaly.false_positive"
    after_state = audit_recorder.events[0]["after_state"]
    assert isinstance(after_state, dict)
    assert after_state["disposition_reason"] == "Legitimate amount — annual licence renewal."


async def test_feedback_summary_suggests_tightening_after_dismissals() -> None:
    anomaly_repo = FakeAnomalyRepository()
    service = _make_service(FakeTransactionRepository(), anomaly_repo)
    for _ in range(5):
        anomaly = _structuring_anomaly()
        anomaly_repo.anomalies[anomaly.id] = anomaly
        await service.disposition_anomaly(
            anomaly_id=anomaly.id,
            status=AnomalyStatus.FALSE_POSITIVE,
            reviewed_by="reviewer-1",
            reason="Legitimate near-threshold amount.",
        )
    confirmed = _structuring_anomaly()
    anomaly_repo.anomalies[confirmed.id] = confirmed
    await service.disposition_anomaly(
        anomaly_id=confirmed.id,
        status=AnomalyStatus.TRUE_POSITIVE,
        reviewed_by="reviewer-1",
    )

    summary = await service.feedback_summary("eng-1")

    assert isinstance(summary["feedback"], list)
    [entry] = [f for f in summary["feedback"] if f["rule"] == "threshold_structuring"]
    assert entry["dismissed"] == 5
    assert entry["confirmed"] == 1
    assert entry["false_positive_rate"] == round(5 / 6, 4)
    [suggestion] = [s for s in summary["suggestions"] if s["rule"] == "threshold_structuring"]
    assert suggestion["suggested_value"] == 0.98
    assert suggestion["requires_human_approval"] is True


async def test_approved_threshold_is_stored_audited_and_honoured_by_scan() -> None:
    transaction_repo = FakeTransactionRepository()
    anomaly_repo = FakeAnomalyRepository()
    audit_recorder = FakeAuditTrailRecorder()
    rule_configs = FakeRuleConfigRepository()
    service = _make_service(
        transaction_repo,
        anomaly_repo,
        audit_recorder=audit_recorder,
        rule_configs=rule_configs,
    )
    for _ in range(5):
        anomaly = _structuring_anomaly()
        anomaly_repo.anomalies[anomaly.id] = anomaly
        await service.disposition_anomaly(
            anomaly_id=anomaly.id,
            status=AnomalyStatus.FALSE_POSITIVE,
            reviewed_by="reviewer-1",
            reason="Legitimate near-threshold amount.",
        )
    confirmed = _structuring_anomaly()
    anomaly_repo.anomalies[confirmed.id] = confirmed
    await service.disposition_anomaly(
        anomaly_id=confirmed.id,
        status=AnomalyStatus.TRUE_POSITIVE,
        reviewed_by="reviewer-1",
    )

    approved = await service.approve_threshold_suggestion(
        rule="threshold_structuring",
        parameter="structuring_floor_pct",
        suggested_value=0.98,
        actor_id="approver-1",
        engagement_id="eng-1",
    )

    assert approved.config == {"structuring_floor_pct": 0.98}
    assert any(e["action"] == "risk.rule_threshold_approved" for e in audit_recorder.events)
    assert [c.rule for c in await service.list_rule_configs()] == ["threshold_structuring"]

    # The approved floor (98% = $9,800) now governs the scan: $9,600 no longer
    # flags as structuring, while $9,900 still does.
    await service.import_transactions(
        engagement_id="eng-1",
        records=[
            {
                "amount": Decimal("9600.00"),
                "currency": "USD",
                "source_system": "test",
                "transaction_date": date(2026, 2, 1),
                "raw_payload": {"vendor_name": "Acme", "external_id": "TXN-T1"},
            },
            {
                "amount": Decimal("9900.00"),
                "currency": "USD",
                "source_system": "test",
                "transaction_date": date(2026, 2, 2),
                "raw_payload": {"vendor_name": "Acme", "external_id": "TXN-T2"},
            },
        ],
        created_by="user-1",
    )
    anomalies = await service.scan_for_anomalies(engagement_id="eng-1")
    structuring = [a for a in anomalies if a.anomaly_type == AnomalyType.THRESHOLD_STRUCTURING]
    assert len(structuring) == 1
    assert structuring[0].details["amount"] == "9900.00"


async def test_approve_refuses_a_stale_value() -> None:
    anomaly_repo = FakeAnomalyRepository()
    service = _make_service(
        FakeTransactionRepository(), anomaly_repo, rule_configs=FakeRuleConfigRepository()
    )
    for _ in range(5):
        anomaly = _structuring_anomaly()
        anomaly_repo.anomalies[anomaly.id] = anomaly
        await service.disposition_anomaly(
            anomaly_id=anomaly.id,
            status=AnomalyStatus.FALSE_POSITIVE,
            reviewed_by="reviewer-1",
            reason="Legitimate near-threshold amount.",
        )
    confirmed = _structuring_anomaly()
    anomaly_repo.anomalies[confirmed.id] = confirmed
    await service.disposition_anomaly(
        anomaly_id=confirmed.id,
        status=AnomalyStatus.TRUE_POSITIVE,
        reviewed_by="reviewer-1",
    )

    with pytest.raises(ValidationError):
        await service.approve_threshold_suggestion(
            rule="threshold_structuring",
            parameter="structuring_floor_pct",
            suggested_value=0.92,
            actor_id="approver-1",
            engagement_id="eng-1",
        )


async def test_approve_without_a_live_suggestion_is_refused() -> None:
    service = _make_service(
        FakeTransactionRepository(),
        FakeAnomalyRepository(),
        rule_configs=FakeRuleConfigRepository(),
    )

    with pytest.raises(ValidationError):
        await service.approve_threshold_suggestion(
            rule="threshold_structuring",
            parameter="structuring_floor_pct",
            suggested_value=0.98,
            actor_id="approver-1",
            engagement_id="eng-1",
        )


async def test_list_rule_configs_is_empty_without_approvals() -> None:
    service = _make_service(
        FakeTransactionRepository(),
        FakeAnomalyRepository(),
        rule_configs=FakeRuleConfigRepository(),
    )
    assert await service.list_rule_configs() == []
