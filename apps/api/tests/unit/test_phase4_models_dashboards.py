"""Unit tests for Phase 4 — the fraud-ensemble model registry (versions,
promote/rollback, drift, calibration) and configurable dashboards (widgets,
sharing, live aggregates). All against in-memory fakes, no database.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from auditmind_api.dashboards.application.services import (
    DashboardService,
    validate_widgets,
)
from auditmind_api.dashboards.domain.entities import DashboardConfig
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    ModelVersion,
    RiskScore,
    Transaction,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER = "22222222-2222-2222-2222-222222222222"
_ACTOR = "33333333-3333-3333-3333-333333333333"
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)

_V1_WEIGHTS = {
    "rule_engine": 0.40,
    "isolation_forest": 0.30,
    "hdbscan_cohort": 0.15,
    "graph_centrality": 0.15,
}
_V2_WEIGHTS = {
    "rule_engine": 0.90,
    "isolation_forest": 0.05,
    "hdbscan_cohort": 0.025,
    "graph_centrality": 0.025,
}


# ---------------------------------------------------------------------- fakes


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


class FakeModelVersionRepository:
    def __init__(self) -> None:
        self.versions: list[ModelVersion] = [
            ModelVersion(
                id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                version="v1",
                weights=dict(_V1_WEIGHTS),
                is_active=True,
                is_archived=False,
                notes="seeded",
                created_by=None,
                created_at=_NOW,
            )
        ]

    async def list(self) -> list[ModelVersion]:
        return sorted(self.versions, key=lambda v: v.created_at, reverse=True)

    async def get(self, version_id: str) -> ModelVersion | None:
        return next((v for v in self.versions if v.id == version_id), None)

    async def get_active(self) -> ModelVersion | None:
        return next((v for v in self.versions if v.is_active), None)

    async def create(
        self, *, version: str, weights: dict[str, float], notes: str | None, created_by: str
    ) -> ModelVersion:
        created = ModelVersion(
            id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            version=version,
            weights=dict(weights),
            is_active=False,
            is_archived=False,
            notes=notes,
            created_by=created_by,
            created_at=_NOW,
        )
        self.versions.append(created)
        return created

    async def set_active(self, version_id: str) -> ModelVersion:
        updated: ModelVersion | None = None
        for i, v in enumerate(self.versions):
            if v.id == version_id:
                updated = ModelVersion(**{**v.__dict__, "is_active": True, "is_archived": False})
                self.versions[i] = updated
            elif v.is_active:
                self.versions[i] = ModelVersion(**{**v.__dict__, "is_active": False})
        assert updated is not None
        return updated

    async def set_archived(self, version_id: str, *, archived: bool) -> ModelVersion:
        for i, v in enumerate(self.versions):
            if v.id == version_id:
                updated = ModelVersion(**{**v.__dict__, "is_archived": archived})
                self.versions[i] = updated
                return updated
        raise AssertionError("version not found")


class FakeTransactionRepository:
    def __init__(self, transactions: list[Transaction] | None = None) -> None:
        self.transactions: list[Transaction] = transactions or []

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        self.transactions.extend(transactions)
        return transactions

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        return [t for t in self.transactions if t.engagement_id == engagement_id]


class FakeAnomalyRepository:
    def __init__(self, anomalies: list[Anomaly] | None = None) -> None:
        self.anomalies: list[Anomaly] = anomalies or []

    async def bulk_create(self, anomalies: list[Anomaly]) -> list[Anomaly]:
        self.anomalies.extend(anomalies)
        return anomalies

    async def list_for_engagement(self, engagement_id: str) -> list[Anomaly]:
        return [a for a in self.anomalies if a.engagement_id == engagement_id]

    async def get(self, anomaly_id: str) -> Anomaly | None:
        return next((a for a in self.anomalies if a.id == anomaly_id), None)


class FakeRiskScoreRepository:
    def __init__(self, scores: list[RiskScore] | None = None) -> None:
        self.scores: list[RiskScore] = scores or []

    async def bulk_upsert(self, scores: list[RiskScore]) -> list[RiskScore]:
        self.scores.extend(scores)
        return scores

    async def list_for_engagement(self, engagement_id: str) -> list[RiskScore]:
        return [s for s in self.scores if s.engagement_id == engagement_id]

    async def get(self, score_id: str) -> RiskScore | None:
        return next((s for s in self.scores if s.id == score_id), None)


class FakeVendorCentralitySource:
    def __init__(self, counts: dict[str, int] | None = None) -> None:
        self.counts = counts or {}

    async def get_vendor_transaction_counts(self, *, engagement_id: str) -> dict[str, int]:
        return self.counts


def _transaction(tx_id: str, vendor: str = "Acme") -> Transaction:
    return Transaction(
        id=tx_id,
        engagement_id=_ENGAGEMENT,
        source_system="manual_import",
        amount=Decimal("5000"),
        currency="USD",
        transaction_date=date(2026, 11, 1),
        raw_payload={"vendor_name": vendor},
        created_by=_ACTOR,
        created_at=_NOW,
    )


def _anomaly(
    anomaly_id: str,
    transaction_id: str | None,
    severity: AnomalySeverity = AnomalySeverity.CRITICAL,
    status: AnomalyStatus = AnomalyStatus.OPEN,
) -> Anomaly:
    return Anomaly(
        id=anomaly_id,
        engagement_id=_ENGAGEMENT,
        anomaly_type=AnomalyType.ROUND_DOLLAR,
        severity=severity,
        status=status,
        detected_at=_NOW,
        transaction_id=transaction_id,
    )


def _risk_score(
    score_id: str, transaction_id: str, score: str, version: str, computed_at: datetime
) -> RiskScore:
    return RiskScore(
        id=score_id,
        engagement_id=_ENGAGEMENT,
        subject_type="transaction",
        subject_id=transaction_id,
        score=Decimal(score),
        score_version=version,
        contributing_factors={},
        computed_at=computed_at,
    )


def _make_risk_service(
    *,
    versions: FakeModelVersionRepository | None = None,
    transactions: list[Transaction] | None = None,
    anomalies: list[Anomaly] | None = None,
    scores: list[RiskScore] | None = None,
    vendor_counts: dict[str, int] | None = None,
    audit: FakeAuditRecorder | None = None,
) -> RiskService:
    return RiskService(
        transaction_repository=FakeTransactionRepository(transactions),
        anomaly_repository=FakeAnomalyRepository(anomalies),
        audit_recorder=audit or FakeAuditRecorder(),
        risk_score_repository=FakeRiskScoreRepository(scores),
        vendor_centrality_source=FakeVendorCentralitySource(vendor_counts),
        model_version_repository=versions if versions is not None else FakeModelVersionRepository(),
    )


# ------------------------------------------------------- model registry tests


async def test_create_model_version_validates_weights() -> None:
    service = _make_risk_service()
    with pytest.raises(ValidationError, match="exactly the signals"):
        await service.create_model_version(
            version="v2",
            weights={"rule_engine": 1.0},
            notes=None,
            actor_id=_ACTOR,
            engagement_id=_ENGAGEMENT,
        )
    with pytest.raises(ValidationError, match="between 0 and 1"):
        await service.create_model_version(
            version="v2",
            weights={**_V2_WEIGHTS, "rule_engine": 1.5},
            notes=None,
            actor_id=_ACTOR,
            engagement_id=_ENGAGEMENT,
        )
    with pytest.raises(ValidationError, match="sum to more than 0"):
        await service.create_model_version(
            version="v2",
            weights={k: 0.0 for k in _V1_WEIGHTS},
            notes=None,
            actor_id=_ACTOR,
            engagement_id=_ENGAGEMENT,
        )


async def test_create_model_version_rejects_duplicate_and_records_audit() -> None:
    audit = FakeAuditRecorder()
    service = _make_risk_service(audit=audit)
    with pytest.raises(ValidationError, match="already exists"):
        await service.create_model_version(
            version="v1",
            weights=dict(_V2_WEIGHTS),
            notes=None,
            actor_id=_ACTOR,
            engagement_id=_ENGAGEMENT,
        )
    created = await service.create_model_version(
        version="v2",
        weights=dict(_V2_WEIGHTS),
        notes="rule-heavy",
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    assert created.version == "v2"
    assert created.is_active is False
    assert created.weights == _V2_WEIGHTS
    assert audit.events[-1]["action"] == "risk.model_version_created"


async def test_promote_deactivates_previous_and_archive_rules() -> None:
    audit = FakeAuditRecorder()
    versions = FakeModelVersionRepository()
    service = _make_risk_service(versions=versions, audit=audit)
    created = await service.create_model_version(
        version="v2",
        weights=dict(_V2_WEIGHTS),
        notes=None,
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    promoted = await service.promote_model_version(
        version_id=created.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
    )
    assert promoted.is_active is True
    assert (await versions.get_active()).version == "v2"  # type: ignore[union-attr]
    assert (await versions.get("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")).is_active is False  # type: ignore[union-attr]
    assert audit.events[-1]["action"] == "risk.model_version_promoted"

    # The active version cannot be archived; an archived version cannot be promoted.
    with pytest.raises(ValidationError, match="cannot be archived"):
        await service.archive_model_version(
            version_id=created.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
        )
    await service.promote_model_version(
        version_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    archived = await service.archive_model_version(
        version_id=created.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
    )
    assert archived.is_archived is True
    with pytest.raises(ValidationError, match="cannot be promoted"):
        await service.promote_model_version(
            version_id=created.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
        )
    with pytest.raises(NotFoundError):
        await service.promote_model_version(
            version_id="99999999-9999-9999-9999-999999999999",
            actor_id=_ACTOR,
            engagement_id=_ENGAGEMENT,
        )


async def test_compute_scores_use_active_version_weights_and_stamp() -> None:
    # One transaction, one critical rule anomaly, a one-transaction vendor:
    # rule_engine signal 100, graph_centrality signal 90 (1 of 10 to be
    # "established"). Default v1 weights give (0.40*100 + 0.15*90)/0.55 =
    # 97.27; the rule-heavy v2 weights give (0.90*100 + 0.025*90)/0.925 = 99.73.
    versions = FakeModelVersionRepository()
    txns = [_transaction("t1")]
    anomalies = [_anomaly("a1", "t1")]
    service = _make_risk_service(
        versions=versions, transactions=txns, anomalies=anomalies, vendor_counts={"acme": 1}
    )
    scores_v1 = await service.compute_risk_scores(engagement_id=_ENGAGEMENT)
    assert scores_v1[0].score_version == "v1"
    assert scores_v1[0].score == Decimal("97.27")

    created = await service.create_model_version(
        version="v2",
        weights=dict(_V2_WEIGHTS),
        notes=None,
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    await service.promote_model_version(
        version_id=created.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
    )
    scores_v2 = await service.compute_risk_scores(engagement_id=_ENGAGEMENT)
    assert scores_v2[0].score_version == "v2"
    assert scores_v2[0].score == Decimal("99.73")


async def test_model_drift_empty_then_two_versions() -> None:
    service = _make_risk_service()
    empty = await service.model_drift(_ENGAGEMENT)
    assert empty.older_version is None and empty.psi is None and empty.buckets == []

    scores = [
        _risk_score(f"s{i}", f"t{i}", "10", "v1", _NOW - timedelta(days=2)) for i in range(4)
    ] + [_risk_score(f"s{4 + i}", f"t{4 + i}", "90", "v2", _NOW) for i in range(4)]
    service = _make_risk_service(scores=scores)
    drift = await service.model_drift(_ENGAGEMENT)
    assert drift.older_version == "v1" and drift.newer_version == "v2"
    assert drift.older_mean == 10.0 and drift.newer_mean == 90.0
    assert drift.psi is not None and drift.psi > 0
    assert len(drift.buckets) == 4
    assert abs(sum(b.actual_share for b in drift.buckets) - 1.0) < 1e-9


async def test_model_calibration_confirmed_rate_and_empty_buckets() -> None:
    scores = [
        _risk_score("s1", "t1", "95", "v2", _NOW),
        _risk_score("s2", "t2", "92", "v2", _NOW),
        _risk_score("s3", "t3", "20", "v2", _NOW),
    ]
    anomalies = [
        _anomaly("a1", "t1", status=AnomalyStatus.TRUE_POSITIVE),
        _anomaly("a2", "t2", status=AnomalyStatus.OPEN),
    ]
    service = _make_risk_service(scores=scores, anomalies=anomalies)
    calibration = await service.model_calibration(_ENGAGEMENT)
    assert calibration.score_version == "v2"
    assert len(calibration.buckets) == 10
    top = calibration.buckets[9]
    assert top.transaction_count == 2 and top.flagged_count == 2
    assert top.confirmed_rate == 0.5
    low = calibration.buckets[2]
    assert low.transaction_count == 1 and low.flagged_count == 0
    assert low.confirmed_rate is None

    empty = await _make_risk_service().model_calibration(_ENGAGEMENT)
    assert empty.score_version is None and empty.buckets == []


# ------------------------------------------------------------ dashboard tests


class FakeDashboardRepository:
    def __init__(self) -> None:
        self.dashboards: list[DashboardConfig] = []

    async def list_for_engagement(self, engagement_id: str) -> list[DashboardConfig]:
        return [d for d in self.dashboards if d.engagement_id == engagement_id]

    async def get(self, dashboard_id: str) -> DashboardConfig | None:
        return next((d for d in self.dashboards if d.id == dashboard_id), None)

    async def get_by_share_token(self, share_token: str) -> DashboardConfig | None:
        return next(
            (d for d in self.dashboards if d.share_token == share_token and d.is_shared),
            None,
        )

    async def create(self, *, engagement_id: str, name: str, widgets, created_by: str):  # type: ignore[no-untyped-def]
        created = DashboardConfig(
            id="dddddddd-dddd-dddd-dddd-dddddddddddd",
            engagement_id=engagement_id,
            name=name,
            widgets=list(widgets),
            is_shared=False,
            share_token=None,
            created_by=created_by,
            created_at=_NOW,
            updated_at=_NOW,
        )
        self.dashboards.append(created)
        return created

    async def update(self, dashboard_id: str, *, name, widgets):  # type: ignore[no-untyped-def]
        for i, d in enumerate(self.dashboards):
            if d.id == dashboard_id:
                updated = DashboardConfig(
                    **{
                        **d.__dict__,
                        "name": name if name is not None else d.name,
                        "widgets": widgets if widgets is not None else d.widgets,
                        "updated_at": _NOW,
                    }
                )
                self.dashboards[i] = updated
                return updated
        return None

    async def set_share(self, dashboard_id: str, *, shared: bool, share_token: str | None):  # type: ignore[no-untyped-def]
        for i, d in enumerate(self.dashboards):
            if d.id == dashboard_id:
                updated = DashboardConfig(
                    **{**d.__dict__, "is_shared": shared, "share_token": share_token}
                )
                self.dashboards[i] = updated
                return updated
        return None

    async def soft_delete(self, dashboard_id: str) -> None:
        self.dashboards = [d for d in self.dashboards if d.id != dashboard_id]


class FakeDashboardDataSource:
    async def heatmap(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return [{"anomaly_type": "round_dollar", "severity": "high", "count": 3}]

    async def vendor_network(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return (
            [{"name": "acme", "transaction_count": 5, "anomaly_count": 1}],
            [{"source": "acme", "target": "acme ltd", "shared_entity_id": "e1"}],
        )

    async def trends(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return [
            {
                "month": "2026-11",
                "transaction_count": 5,
                "anomaly_count": 1,
                "mean_risk_score": 42.5,
            }
        ]

    async def top_findings(self, engagement_id: str, *, limit: int = 10):  # type: ignore[no-untyped-def]
        return [{"id": "f1", "title": "Duplicate payments", "severity": "high", "status": "draft"}]

    async def gold_marts(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return {
            "findings_by_severity": [{"severity": "high", "finding_count": 2}],
            "risk_by_vendor": [
                {"vendor": "acme", "txn_count": 5, "mean_amount": 100.0, "max_amount": 500.0}
            ],
        }


def _make_dashboard_service(
    audit: FakeAuditRecorder | None = None,
) -> tuple[DashboardService, FakeDashboardRepository]:
    repo = FakeDashboardRepository()
    service = DashboardService(
        repository=repo,  # type: ignore[arg-type]
        data_source=FakeDashboardDataSource(),  # type: ignore[arg-type]
        audit_recorder=audit or FakeAuditRecorder(),  # type: ignore[arg-type]
    )
    return service, repo


def test_validate_widgets_rejects_bad_configs() -> None:
    with pytest.raises(ValidationError, match="at least one widget"):
        validate_widgets([])
    with pytest.raises(ValidationError, match="Unknown widget type"):
        validate_widgets([{"type": "pie", "title": "Pie"}])
    with pytest.raises(ValidationError, match="non-empty title"):
        validate_widgets([{"type": "heatmap", "title": "  "}])
    with pytest.raises(ValidationError, match="more than once"):
        validate_widgets(
            [
                {"type": "heatmap", "title": "A"},
                {"type": "heatmap", "title": "B"},
            ]
        )
    with pytest.raises(ValidationError, match="at most 8 widgets"):
        validate_widgets([{"type": t, "title": t} for t in ["heatmap"] * 9])
    assert validate_widgets([{"type": "trends", "title": "Trends"}])[0].type == "trends"


async def test_dashboard_crud_is_engagement_scoped() -> None:
    service, _ = _make_dashboard_service()
    created = await service.create_dashboard(
        engagement_id=_ENGAGEMENT,
        name="Risk overview",
        widgets=[{"type": "heatmap", "title": "Heatmap"}],
        actor_id=_ACTOR,
    )
    assert created.name == "Risk overview"
    assert (await service.list_dashboards(_ENGAGEMENT))[0].id == created.id
    assert await service.list_dashboards(_OTHER) == []
    with pytest.raises(NotFoundError):
        await service.get_dashboard(created.id, _OTHER)
    with pytest.raises(ValidationError, match="non-empty name"):
        await service.create_dashboard(
            engagement_id=_ENGAGEMENT,
            name="   ",
            widgets=[{"type": "trends", "title": "T"}],
            actor_id=_ACTOR,
        )


async def test_dashboard_data_only_computes_included_widgets() -> None:
    service, _ = _make_dashboard_service()
    created = await service.create_dashboard(
        engagement_id=_ENGAGEMENT,
        name="Trends only",
        widgets=[{"type": "trends", "title": "Trends"}],
        actor_id=_ACTOR,
    )
    _, data = await service.get_dashboard_data(dashboard_id=created.id, engagement_id=_ENGAGEMENT)
    assert data.trends is not None and len(data.trends) == 1
    assert data.trends[0].month == "2026-11"
    assert data.heatmap is None and data.vendor_network_nodes is None
    assert data.top_findings is None


async def test_dashboard_share_token_is_the_credential_and_revocable() -> None:
    audit = FakeAuditRecorder()
    service, _ = _make_dashboard_service(audit)
    created = await service.create_dashboard(
        engagement_id=_ENGAGEMENT,
        name="Shared",
        widgets=[{"type": "top_findings", "title": "Top findings"}],
        actor_id=_ACTOR,
    )
    with pytest.raises(NotFoundError):
        await service.get_shared_dashboard_data(share_token="no-such-token")
    shared = await service.share_dashboard(
        dashboard_id=created.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    assert shared.is_shared is True and shared.share_token is not None
    assert audit.events[-1]["action"] == "dashboards.dashboard_shared"
    dashboard, data = await service.get_shared_dashboard_data(
        share_token=shared.share_token  # type: ignore[arg-type]
    )
    assert dashboard.id == created.id
    assert data.top_findings is not None and data.top_findings[0].title == "Duplicate payments"
    # Unsharing clears the token: the old link stops working immediately.
    unshared = await service.unshare_dashboard(
        dashboard_id=created.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    assert unshared.is_shared is False and unshared.share_token is None
    with pytest.raises(NotFoundError):
        await service.get_shared_dashboard_data(share_token=shared.share_token)  # type: ignore[arg-type]
