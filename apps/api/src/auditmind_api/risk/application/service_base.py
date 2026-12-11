"""Shared state for the risk application service and its mixins (split from services.py)."""

from __future__ import annotations

from typing import Any

import structlog

from auditmind_api.risk.application.llm_verbalisation import (
    GatewayAnomalyVerbaliser,
)
from auditmind_api.risk.domain.entities import (
    AnomalySeverity,
)
from auditmind_api.risk.domain.ports import (
    AnomalyRepository,
    AuditTrailRecorder,
    DataQualityReportRecorder,
    ExperimentRepository,
    ModelEndpointRepository,
    ModelVersionRepository,
    RiskScoreRepository,
    RuleConfigRepository,
    TransactionRepository,
    VendorCentralitySource,
    VerbalisationSettingsRepository,
)

#: Score buckets used by the drift comparison (quartiles of the 0–100 scale).
_DRIFT_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("0–25", 0.0, 25.0),
    ("25–50", 25.0, 50.0),
    ("50–75", 50.0, 75.0),
    ("75–100", 75.0, 100.0),
)

#: PSI smoothing for a zero bucket share — see ``model_drift``.
_PSI_EPSILON = 0.0001

_SEVERITY_RANK: dict[AnomalySeverity, int] = {
    AnomalySeverity.LOW: 0,
    AnomalySeverity.MEDIUM: 1,
    AnomalySeverity.HIGH: 2,
    AnomalySeverity.CRITICAL: 3,
}

_CURRENT_SCORE_VERSION = "v1"

logger = structlog.get_logger(__name__)


class RiskServiceBase:
    def __init__(
        self,
        transaction_repository: TransactionRepository,
        anomaly_repository: AnomalyRepository,
        audit_recorder: AuditTrailRecorder,
        risk_score_repository: RiskScoreRepository,
        vendor_centrality_source: VendorCentralitySource,
        data_quality_report_recorder: DataQualityReportRecorder | None = None,
        model_version_repository: ModelVersionRepository | None = None,
        experiment_repository: ExperimentRepository | None = None,
        endpoint_repository: ModelEndpointRepository | None = None,
        rule_config_repository: RuleConfigRepository | None = None,
        verbalisation_settings_repository: VerbalisationSettingsRepository | None = None,
        anomaly_verbaliser: GatewayAnomalyVerbaliser | None = None,
    ) -> None:
        """``data_quality_report_recorder`` is optional (default ``None``) for backward
        compatibility: existing callers constructing the service with the original five
        arguments keep working, and imports proceed with no DQ report persisted. The
        FastAPI dependency wires the real Postgres recorder, so in production every import
        batch — valid or invalid — leaves a report row. ``model_version_repository`` is
        likewise optional: without it scoring falls back to the hardcoded ``v1`` weights
        (the pre-Phase-4 behaviour) and registry reads return an empty list.
        ``experiment_repository`` / ``endpoint_repository`` follow the same pattern: without
        them the experiments/serving methods raise ``NotFoundError`` (nothing stored) rather
        than failing at construction. ``rule_config_repository`` is likewise optional:
        without it the scan and standing eval run on engine defaults and the
        feedback-approval path raises (nothing to approve into).
        ``verbalisation_settings_repository`` / ``anomaly_verbaliser`` are likewise
        optional: without them the LLM verbalisation leg is unavailable (the toggle
        reads as disabled, and an attempted verbalisation abstains as
        ``not_configured``) and the explanation stays deterministic."""
        self._transactions = transaction_repository
        self._anomalies = anomaly_repository
        self._audit = audit_recorder
        self._risk_scores = risk_score_repository
        self._vendor_centrality = vendor_centrality_source
        self._dq_reports = data_quality_report_recorder
        self._model_versions = model_version_repository
        self._experiments = experiment_repository
        self._endpoints = endpoint_repository
        self._rule_configs = rule_config_repository
        self._verbalisation_settings = verbalisation_settings_repository
        self._anomaly_verbaliser = anomaly_verbaliser

    async def _rule_config_overrides(self) -> dict[str, dict[str, Any]]:
        """Approved threshold overrides from the rule-config store, as
        ``rule -> {parameter: value}``. Empty when no store is wired (engine
        defaults) or when nothing has been approved yet. A read failure
        degrades to defaults rather than failing the scan — the same
        best-effort reasoning ``_persist_data_quality_report`` applies to the
        audit report."""
        if self._rule_configs is None:
            return {}
        try:
            configs = await self._rule_configs.list()
        except Exception:
            return {}
        return {config.rule: dict(config.config) for config in configs}
