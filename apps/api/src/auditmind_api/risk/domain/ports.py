"""Repository ports for the Risk & Anomaly Detection context."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalyStatus,
    AnomalyType,
    DataQualityReportRecord,
    EndpointStatus,
    ExperimentRun,
    ExperimentStatus,
    ModelEndpoint,
    ModelVersion,
    RiskScore,
    RuleConfig,
    Transaction,
    VerbalisationSettings,
)


class DataQualityReportRecorder(Protocol):
    """Persistence for data-quality reports — the audit record of every import batch,
    valid or invalid. Append-only: there is deliberately no update or delete method,
    matching the migration's SELECT/INSERT-only grants."""

    async def record(self, report: DataQualityReportRecord) -> DataQualityReportRecord: ...

    async def get(self, report_id: str) -> DataQualityReportRecord | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[DataQualityReportRecord]: ...


class TransactionRepository(Protocol):
    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]: ...

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]: ...


class AnomalyRepository(Protocol):
    async def bulk_create(self, anomalies: list[Anomaly]) -> list[Anomaly]: ...

    async def list_for_engagement(self, engagement_id: str) -> list[Anomaly]: ...

    async def get(self, anomaly_id: str) -> Anomaly | None: ...

    async def list_open_by_type_for_engagement(
        self, *, engagement_id: str, anomaly_type: AnomalyType
    ) -> list[Anomaly]:
        """Backs the scan's dedup check: never raise a second ``open`` anomaly of the same type for
        a transaction (or, for the population-level Benford check, for the engagement) that already
        has one outstanding — re-running a scan is idempotent with respect to what's still
        unreviewed, rather than flooding the queue with repeats of the same unreviewed finding."""
        ...

    async def update_disposition(
        self,
        *,
        anomaly_id: str,
        status: AnomalyStatus,
        reviewed_by: str,
        reviewed_at: datetime,
        disposition_reason: str | None = None,
    ) -> None: ...


class RuleConfigRepository(Protocol):
    """The rule-config store (``risk.rule_configs``): approved threshold overrides,
    one row per rule, holding only the overridden keys. Absence of a row means
    "engine defaults" — the store never needs a row per rule to be complete.
    Append-mostly: an approval upserts the rule's row (the new value replaces
    the old, with the approver and time recorded); there is no delete — a
    reverted threshold is a new approved value, so the history of what was in
    force stays in the audit trail, not in a deleted row."""

    async def get(self, rule: str) -> RuleConfig | None: ...

    async def list(self) -> list[RuleConfig]: ...

    async def upsert(self, *, rule: str, config: dict[str, Any], updated_by: str) -> RuleConfig: ...


class VerbalisationSettingsRepository(Protocol):
    """The per-engagement LLM verbalisation toggle
    (``risk.verbalisation_settings``): one row per engagement, upserted on
    change. Absence of a row means disabled — the store never needs a row
    per engagement to be complete. Every upsert sets ``eval_pending`` true,
    flagging that the standing eval must re-run under the new setting."""

    async def get(self, engagement_id: str) -> VerbalisationSettings | None: ...

    async def upsert(
        self,
        *,
        engagement_id: str,
        llm_verbalisation_enabled: bool,
        enabled_by: str,
    ) -> VerbalisationSettings: ...


class RiskScoreRepository(Protocol):
    async def bulk_upsert(self, scores: list[RiskScore]) -> list[RiskScore]:
        """Idempotent per ``(subject_type, subject_id, score_version)`` (the migration's unique
        constraint) — recomputing under the same model version refreshes the existing row rather
        than accumulating duplicates, since Isolation Forest and HDBSCAN are both
        population-relative and a score can legitimately change between runs."""
        ...

    async def list_for_engagement(self, engagement_id: str) -> list[RiskScore]: ...

    async def get(self, score_id: str) -> RiskScore | None: ...


class ExperimentRepository(Protocol):
    """MLflow-style experiment runs — engagement-scoped, append-mostly: a run's
    metrics and params grow by logging, never by rewriting history."""

    async def create(self, run: ExperimentRun) -> ExperimentRun: ...

    async def get(self, run_id: str) -> ExperimentRun | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[ExperimentRun]: ...

    async def log_metrics(
        self, run_id: str, *, params: dict[str, Any], metrics: dict[str, float]
    ) -> ExperimentRun: ...

    async def set_status(self, run_id: str, *, status: ExperimentStatus) -> ExperimentRun: ...


class ModelEndpointRepository(Protocol):
    """Serving endpoints — engagement-scoped. Names are unique per engagement."""

    async def create(self, endpoint: ModelEndpoint) -> ModelEndpoint: ...

    async def get(self, endpoint_id: str) -> ModelEndpoint | None: ...

    async def get_by_name(self, *, engagement_id: str, name: str) -> ModelEndpoint | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[ModelEndpoint]: ...

    async def set_status(
        self, endpoint_id: str, *, status: EndpointStatus, url: str | None
    ) -> ModelEndpoint: ...

    async def delete(self, endpoint_id: str) -> None: ...


class ModelVersionRepository(Protocol):
    """The fraud-ensemble registry. Versions are global (one model for the
    whole deployment), so these methods take no engagement id — membership is
    still checked at the route, and writes are role-gated there."""

    async def list(self) -> list[ModelVersion]: ...

    async def get(self, version_id: str) -> ModelVersion | None: ...

    async def get_active(self) -> ModelVersion | None: ...

    async def create(
        self, *, version: str, weights: dict[str, float], notes: str | None, created_by: str
    ) -> ModelVersion: ...

    async def set_active(self, version_id: str) -> ModelVersion:
        """Marks exactly this version active (and every other inactive) in one
        transaction — the database's partial unique index makes a second active
        row impossible even under a race."""
        ...

    async def set_archived(self, version_id: str, *, archived: bool) -> ModelVersion: ...


class VendorCentralitySource(Protocol):
    """The one thing this context needs from ``kg``'s Neo4j graph — its own minimal protocol
    reading Neo4j directly (through the shared driver, not by importing ``kg``'s
    ``Neo4jGraphStore`` class), the same "define the shape of what you need, never the other
    context's own port or adapter" convention every cross-context read in this codebase already
    follows, applied here to Neo4j instead of Postgres."""

    async def get_vendor_transaction_counts(self, *, engagement_id: str) -> dict[str, int]:
        """Returns ``normalized_vendor_name -> transaction count`` — the graph's degree centrality
        for a Vendor node (the "relational" feature family), keyed by normalized name since
        ``risk.transactions`` has no resolved vendor entity id of its own to join against. Empty
        if ``POST .../knowledge-graph/resolve`` was never run for this engagement — vendor
        resolution is this signal's prerequisite, not something it triggers itself."""
        ...


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal protocol, same
    reasoning as ``reporting.domain.ports.AuditTrailRecorder``, not a shared import between the
    two: the bounded-context boundary applies between contexts, not just between layers."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
    ) -> None: ...
