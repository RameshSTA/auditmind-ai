"""FastAPI dependencies wiring the Risk context into the request lifecycle."""

from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.risk.application.llm_verbalisation import (
    GatewayAnomalyVerbaliser,
)
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.infrastructure.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.risk.infrastructure.neo4j_vendor_centrality import (
    Neo4jVendorCentralitySource,
)
from auditmind_api.risk.infrastructure.repository import (
    PostgresAnomalyRepository,
    PostgresDataQualityReportRepository,
    PostgresExperimentRepository,
    PostgresModelEndpointRepository,
    PostgresModelVersionRepository,
    PostgresRiskScoreRepository,
    PostgresRuleConfigRepository,
    PostgresTransactionRepository,
    PostgresVerbalisationSettingsRepository,
)
from auditmind_api.shared.auth import get_optional_bearer_token
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.neo4j import get_neo4j_driver
from auditmind_api.shared.settings import Settings, get_settings


def get_risk_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    bearer_token: str | None = Depends(get_optional_bearer_token),
) -> RiskService:
    return RiskService(
        transaction_repository=PostgresTransactionRepository(session),
        anomaly_repository=PostgresAnomalyRepository(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
        risk_score_repository=PostgresRiskScoreRepository(session),
        vendor_centrality_source=Neo4jVendorCentralitySource(get_neo4j_driver()),
        data_quality_report_recorder=PostgresDataQualityReportRepository(session),
        model_version_repository=PostgresModelVersionRepository(session),
        experiment_repository=PostgresExperimentRepository(session),
        endpoint_repository=PostgresModelEndpointRepository(session),
        rule_config_repository=PostgresRuleConfigRepository(session),
        verbalisation_settings_repository=PostgresVerbalisationSettingsRepository(session),
        anomaly_verbaliser=GatewayAnomalyVerbaliser(
            gateway_url=settings.anomaly_verbalisation_gateway_url,
            # The caller's own token, forwarded to the orchestrator
            # verbalisation endpoint — it validates the same token
            # independently. None means the gateway leg goes out
            # unauthenticated and reports UNAVAILABLE.
            bearer_token=bearer_token,
        ),
    )


def require_experimental_features(settings: Settings = Depends(get_settings)) -> None:
    """Hides the experimental MLOps routes unless ``experimental_features_enabled`` is set.
    Answers 404 (not 403) so the surface looks absent rather than forbidden."""
    if not settings.experimental_features_enabled:
        raise HTTPException(status_code=404, detail="Not found")
