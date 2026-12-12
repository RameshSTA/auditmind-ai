"""Unit tests for Phase 7 — gold-mart analytics, explainable scores, the
ensemble Playground, MLflow-style experiments, and serving endpoints.

All against in-memory fakes, no database. The explanation math is checked
against the real combiner (contributions sum to the final score); the
Playground scores through the real ``combine_signals``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from auditmind_api.dashboards.application.services import DashboardService
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    AnomalySeverity,
    EndpointStatus,
    ExperimentRun,
    ExperimentStatus,
    ModelEndpoint,
    RiskScore,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError
from tests.unit.test_phase4_models_dashboards import (
    FakeAuditRecorder,
    FakeDashboardDataSource,
    FakeDashboardRepository,
    FakeModelVersionRepository,
)
from tests.unit.test_risk_service import (
    FakeAnomalyRepository,
    FakeAuditTrailRecorder,
    FakeRiskScoreRepository,
    FakeTransactionRepository,
    FakeVendorCentralitySource,
)

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER_ENGAGEMENT = "22222222-2222-2222-2222-222222222222"
_ACTOR = "33333333-3333-3333-3333-333333333333"
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _score() -> RiskScore:
    # A stored score with all four signals present, default weights.
    return RiskScore(
        id="44444444-4444-4444-4444-444444444444",
        engagement_id=_ENGAGEMENT,
        subject_type="transaction",
        subject_id="55555555-5555-5555-5555-555555555555",
        score=Decimal("64.50"),
        score_version="v1",
        contributing_factors={
            "rule_engine": {"value": 75.0, "weight": 0.40},
            "isolation_forest": {"value": 60.0, "weight": 0.30},
            "hdbscan_cohort": {"value": 100.0, "weight": 0.15},
            "graph_centrality": {"value": 10.0, "weight": 0.15},
            "final_score": 64.50,
        },
        computed_at=_NOW,
    )


class FakeExperimentRepository:
    def __init__(self) -> None:
        self.runs: dict[str, ExperimentRun] = {}

    async def create(self, run: ExperimentRun) -> ExperimentRun:
        self.runs[run.id] = run
        return run

    async def get(self, run_id: str) -> ExperimentRun | None:
        return self.runs.get(run_id)

    async def list_for_engagement(self, engagement_id: str) -> list[ExperimentRun]:
        return [r for r in self.runs.values() if r.engagement_id == engagement_id]

    async def log_metrics(self, run_id: str, **kwargs: object) -> ExperimentRun:
        run = self.runs[run_id]
        params = kwargs.get("params", {})
        metrics = kwargs.get("metrics", {})
        assert isinstance(params, dict) and isinstance(metrics, dict)
        merged_params = {**run.params, **params}
        merged_metrics = {**run.metrics, **metrics}
        updated = ExperimentRun(
            **{**run.__dict__, "params": merged_params, "metrics": merged_metrics}
        )
        self.runs[run_id] = updated
        return updated

    async def set_status(self, run_id: str, *, status: ExperimentStatus) -> ExperimentRun:
        run = self.runs[run_id]
        updated = ExperimentRun(**{**run.__dict__, "status": status})
        self.runs[run_id] = updated
        return updated


class FakeEndpointRepository:
    def __init__(self) -> None:
        self.endpoints: dict[str, ModelEndpoint] = {}

    async def create(self, endpoint: ModelEndpoint) -> ModelEndpoint:
        self.endpoints[endpoint.id] = endpoint
        return endpoint

    async def get(self, endpoint_id: str) -> ModelEndpoint | None:
        return self.endpoints.get(endpoint_id)

    async def get_by_name(self, *, engagement_id: str, name: str) -> ModelEndpoint | None:
        for e in self.endpoints.values():
            if e.engagement_id == engagement_id and e.name == name:
                return e
        return None

    async def list_for_engagement(self, engagement_id: str) -> list[ModelEndpoint]:
        return [e for e in self.endpoints.values() if e.engagement_id == engagement_id]

    async def set_status(
        self, endpoint_id: str, *, status: EndpointStatus, url: str | None
    ) -> ModelEndpoint:
        endpoint = self.endpoints[endpoint_id]
        new_url = url if url is not None else endpoint.url
        updated = ModelEndpoint(**{**endpoint.__dict__, "status": status, "url": new_url})
        self.endpoints[endpoint_id] = updated
        return updated

    async def delete(self, endpoint_id: str) -> None:
        self.endpoints.pop(endpoint_id, None)


def _risk_service(
    scores: list[RiskScore] | None = None,
) -> tuple[RiskService, FakeExperimentRepository, FakeEndpointRepository, FakeAuditTrailRecorder]:
    experiments = FakeExperimentRepository()
    endpoints = FakeEndpointRepository()
    audit = FakeAuditTrailRecorder()
    service = RiskService(
        transaction_repository=FakeTransactionRepository(),
        anomaly_repository=FakeAnomalyRepository(),
        audit_recorder=audit,
        risk_score_repository=FakeRiskScoreRepository(),
        vendor_centrality_source=FakeVendorCentralitySource(),
        model_version_repository=FakeModelVersionRepository(),
        experiment_repository=experiments,
        endpoint_repository=endpoints,
    )
    if scores:
        service._risk_scores.scores.update(  # type: ignore[attr-defined]
            {(s.subject_type, s.subject_id, s.score_version): s for s in scores}
        )
    return service, experiments, endpoints, audit


def _dashboard_service() -> DashboardService:
    return DashboardService(
        repository=FakeDashboardRepository(),  # type: ignore[arg-type]
        data_source=FakeDashboardDataSource(),  # type: ignore[arg-type]
        audit_recorder=FakeAuditRecorder(),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- gold marts


async def test_gold_marts_payload() -> None:
    service = _dashboard_service()
    payload = await service.get_gold_marts(_ENGAGEMENT)
    assert payload["engagement_id"] == _ENGAGEMENT
    assert payload["generated_at"]
    assert payload["findings_by_severity"] == [{"severity": "high", "finding_count": 2}]
    assert payload["risk_by_vendor"][0]["vendor"] == "acme"
    assert payload["trends"][0]["month"] == "2026-11"
    assert payload["top_findings"][0]["id"] == "f1"


# ---------------------------------------------------------------- explainability


async def test_explanation_sums_to_final_score() -> None:
    service, _, _, _ = _risk_service(scores=[_score()])
    explanation = await service.get_risk_score_explanation(_score().id, engagement_id=_ENGAGEMENT)
    assert explanation.final_score == 64.50
    assert [c.signal for c in explanation.contributions] == [
        "rule_engine",
        "isolation_forest",
        "hdbscan_cohort",
        "graph_centrality",
    ]
    total = round(sum(c.weighted_contribution for c in explanation.contributions), 2)
    assert total == 64.50
    rule = explanation.contributions[0]
    assert rule.value == 75.0 and rule.weight == 0.40
    assert rule.weighted_contribution == 30.00


async def test_explanation_rejects_other_engagement() -> None:
    service, _, _, _ = _risk_service(scores=[_score()])
    with pytest.raises(NotFoundError):
        await service.get_risk_score_explanation(_score().id, engagement_id=_OTHER_ENGAGEMENT)
    with pytest.raises(NotFoundError):
        await service.get_risk_score_explanation("nope", engagement_id=_ENGAGEMENT)


async def test_explanation_with_missing_signals_renormalises() -> None:
    partial = RiskScore(
        id="66666666-6666-6666-6666-666666666666",
        engagement_id=_ENGAGEMENT,
        subject_type="transaction",
        subject_id="77777777-7777-7777-7777-777777777777",
        score=Decimal("75.00"),
        score_version="v1",
        contributing_factors={
            "rule_engine": {"value": 75.0, "weight": 0.40},
            "final_score": 75.00,
        },
        computed_at=_NOW,
    )
    service, _, _, _ = _risk_service(scores=[partial])
    explanation = await service.get_risk_score_explanation(partial.id, engagement_id=_ENGAGEMENT)
    assert len(explanation.contributions) == 1
    assert explanation.contributions[0].weighted_contribution == 75.00


async def test_playground_scores_through_real_combiner() -> None:
    service, _, _, _ = _risk_service()
    explanation = await service.playground_score(
        rule_severity=AnomalySeverity.HIGH,
        isolation_forest_score=60.0,
        hdbscan_is_noise=True,
        vendor_transaction_count=9,
    )
    # rule 75*0.40 + iforest 60*0.30 + hdbscan 100*0.15 + centrality 10*0.15 = 64.50
    assert explanation.final_score == 64.50
    total = round(sum(c.weighted_contribution for c in explanation.contributions), 2)
    assert total == 64.50


async def test_playground_rejects_bad_weight_override() -> None:
    service, _, _, _ = _risk_service()
    with pytest.raises(ValidationError):
        await service.playground_score(
            rule_severity=None,
            isolation_forest_score=None,
            hdbscan_is_noise=None,
            vendor_transaction_count=None,
            weights={"rule_engine": 0.5},
        )


# ---------------------------------------------------------------- experiments


async def test_experiment_lifecycle() -> None:
    service, _, _, audit = _risk_service()
    run = await service.create_experiment(
        engagement_id=_ENGAGEMENT,
        name="isolation-forest tuning",
        model_name="isolation_forest",
        model_version_id=None,
        params={"n_estimators": 100},
        metrics={"auc": 0.81},
        actor_id=_ACTOR,
    )
    assert run.status is ExperimentStatus.RUNNING
    assert run.metrics == {"auc": 0.81}
    updated = await service.log_experiment_metrics(
        run.id,
        engagement_id=_ENGAGEMENT,
        params={"max_samples": 256},
        metrics={"auc": 0.83, "f1": 0.62},
        actor_id=_ACTOR,
    )
    assert updated.metrics == {"auc": 0.83, "f1": 0.62}
    assert updated.params["n_estimators"] == 100
    completed = await service.complete_experiment(
        run.id, engagement_id=_ENGAGEMENT, status=ExperimentStatus.COMPLETED, actor_id=_ACTOR
    )
    assert completed.status is ExperimentStatus.COMPLETED
    with pytest.raises(ValidationError):
        await service.log_experiment_metrics(
            run.id,
            engagement_id=_ENGAGEMENT,
            params={},
            metrics={"auc": 0.9},
            actor_id=_ACTOR,
        )
    assert any(e["action"] == "risk.experiment_created" for e in audit.events)


async def test_experiment_rejects_non_numeric_metric() -> None:
    service, _, _, _ = _risk_service()
    with pytest.raises(ValidationError):
        await service.create_experiment(
            engagement_id=_ENGAGEMENT,
            name="bad",
            model_name="m",
            model_version_id=None,
            params={},
            metrics={"auc": "high"},
            actor_id=_ACTOR,
        )


async def test_experiment_rejects_unknown_model_version() -> None:
    service, _, _, _ = _risk_service()
    with pytest.raises(ValidationError):
        await service.create_experiment(
            engagement_id=_ENGAGEMENT,
            name="bad",
            model_name="m",
            model_version_id=str(uuid.uuid4()),
            params={},
            metrics={},
            actor_id=_ACTOR,
        )


# ---------------------------------------------------------------- serving endpoints


async def test_endpoint_lifecycle() -> None:
    service, _, _, audit = _risk_service()
    version = await service.create_model_version(
        version="v2",
        weights={
            "rule_engine": 0.40,
            "isolation_forest": 0.30,
            "hdbscan_cohort": 0.15,
            "graph_centrality": 0.15,
        },
        notes=None,
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    endpoint = await service.create_endpoint(
        engagement_id=_ENGAGEMENT,
        name="fraud-scoring",
        model_version_id=version.id,
        actor_id=_ACTOR,
    )
    assert endpoint.status is EndpointStatus.CREATING
    assert endpoint.url is None
    with pytest.raises(ValidationError):
        await service.create_endpoint(
            engagement_id=_ENGAGEMENT,
            name="fraud-scoring",
            model_version_id=version.id,
            actor_id=_ACTOR,
        )
    # Active without a URL is refused.
    with pytest.raises(ValidationError):
        await service.set_endpoint_status(
            endpoint.id,
            engagement_id=_ENGAGEMENT,
            status=EndpointStatus.ACTIVE,
            url=None,
            actor_id=_ACTOR,
        )
    active = await service.set_endpoint_status(
        endpoint.id,
        engagement_id=_ENGAGEMENT,
        status=EndpointStatus.ACTIVE,
        url="https://fraud-scoring.example.internal/v2",
        actor_id=_ACTOR,
    )
    assert active.status is EndpointStatus.ACTIVE
    assert active.url == "https://fraud-scoring.example.internal/v2"
    # Active endpoints cannot be deleted.
    with pytest.raises(ValidationError):
        await service.delete_endpoint(endpoint.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    inactive = await service.set_endpoint_status(
        endpoint.id,
        engagement_id=_ENGAGEMENT,
        status=EndpointStatus.INACTIVE,
        url=None,
        actor_id=_ACTOR,
    )
    assert inactive.status is EndpointStatus.INACTIVE
    assert inactive.url == "https://fraud-scoring.example.internal/v2"
    await service.delete_endpoint(endpoint.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    with pytest.raises(NotFoundError):
        await service.get_endpoint(endpoint.id, engagement_id=_ENGAGEMENT)
    assert any(e["action"] == "risk.endpoint_created" for e in audit.events)


async def test_endpoint_rejects_archived_version() -> None:
    service, _, _, _ = _risk_service()
    version = await service.create_model_version(
        version="v3",
        weights={
            "rule_engine": 0.40,
            "isolation_forest": 0.30,
            "hdbscan_cohort": 0.15,
            "graph_centrality": 0.15,
        },
        notes=None,
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    await service.archive_model_version(
        version_id=version.id, actor_id=_ACTOR, engagement_id=_ENGAGEMENT
    )
    with pytest.raises(ValidationError):
        await service.create_endpoint(
            engagement_id=_ENGAGEMENT,
            name="archived-serving",
            model_version_id=version.id,
            actor_id=_ACTOR,
        )


async def test_failed_endpoint_is_terminal() -> None:
    service, _, _, _ = _risk_service()
    version = await service.create_model_version(
        version="v4",
        weights={
            "rule_engine": 0.40,
            "isolation_forest": 0.30,
            "hdbscan_cohort": 0.15,
            "graph_centrality": 0.15,
        },
        notes=None,
        actor_id=_ACTOR,
        engagement_id=_ENGAGEMENT,
    )
    endpoint = await service.create_endpoint(
        engagement_id=_ENGAGEMENT,
        name="doomed",
        model_version_id=version.id,
        actor_id=_ACTOR,
    )
    await service.set_endpoint_status(
        endpoint.id,
        engagement_id=_ENGAGEMENT,
        status=EndpointStatus.FAILED,
        url=None,
        actor_id=_ACTOR,
    )
    with pytest.raises(ValidationError):
        await service.set_endpoint_status(
            endpoint.id,
            engagement_id=_ENGAGEMENT,
            status=EndpointStatus.ACTIVE,
            url="https://x.example",
            actor_id=_ACTOR,
        )
