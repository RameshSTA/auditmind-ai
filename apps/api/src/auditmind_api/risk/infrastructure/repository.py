"""Postgres-backed implementations of the risk repository ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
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
from auditmind_api.risk.infrastructure.models import (
    AnomalyModel,
    DataQualityReportModel,
    ExperimentRunModel,
    ModelEndpointModel,
    ModelVersionModel,
    RiskScoreModel,
    RuleConfigModel,
    TransactionModel,
    VerbalisationSettingsModel,
)


def _to_data_quality_report_entity(model: DataQualityReportModel) -> DataQualityReportRecord:
    return DataQualityReportRecord(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        batch_id=str(model.batch_id),
        total_records=model.total_records,
        error_count=model.error_count,
        warning_count=model.warning_count,
        is_valid=model.is_valid,
        issues=tuple(dict(issue) for issue in model.issues),
        created_by=str(model.created_by),
        created_at=model.created_at,
    )


class PostgresDataQualityReportRepository:
    """Append-only: ``record`` inserts, ``get``/``list_for_engagement`` read. There is no
    update or delete method — the migration grants SELECT/INSERT only."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, report: DataQualityReportRecord) -> DataQualityReportRecord:
        model = DataQualityReportModel(
            id=uuid.UUID(report.id),
            engagement_id=uuid.UUID(report.engagement_id),
            batch_id=uuid.UUID(report.batch_id),
            total_records=report.total_records,
            error_count=report.error_count,
            warning_count=report.warning_count,
            is_valid=report.is_valid,
            issues=[dict(issue) for issue in report.issues],
            created_by=uuid.UUID(report.created_by),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_data_quality_report_entity(model)

    async def get(self, report_id: str) -> DataQualityReportRecord | None:
        result = await self._session.execute(
            select(DataQualityReportModel).where(DataQualityReportModel.id == report_id)
        )
        model = result.scalars().first()
        return _to_data_quality_report_entity(model) if model else None

    async def list_for_engagement(self, engagement_id: str) -> list[DataQualityReportRecord]:
        result = await self._session.execute(
            select(DataQualityReportModel)
            .where(DataQualityReportModel.engagement_id == engagement_id)
            .order_by(DataQualityReportModel.created_at.desc(), DataQualityReportModel.id.desc())
        )
        return [_to_data_quality_report_entity(m) for m in result.scalars().all()]


def _to_transaction_entity(model: TransactionModel) -> Transaction:
    return Transaction(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        source_system=model.source_system,
        amount=model.amount,
        currency=model.currency,
        transaction_date=model.transaction_date,
        raw_payload=model.raw_payload,
        created_by=str(model.created_by),
        created_at=model.created_at,
    )


def _to_risk_score_entity(model: RiskScoreModel) -> RiskScore:
    return RiskScore(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        subject_type=model.subject_type,
        subject_id=str(model.subject_id),
        score=model.score,
        score_version=model.score_version,
        contributing_factors=model.contributing_factors,
        computed_at=model.computed_at,
    )


def _to_anomaly_entity(model: AnomalyModel) -> Anomaly:
    return Anomaly(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        anomaly_type=AnomalyType(model.anomaly_type),
        severity=AnomalySeverity(model.severity),
        status=AnomalyStatus(model.status),
        detected_at=model.detected_at,
        transaction_id=str(model.transaction_id) if model.transaction_id else None,
        details=model.details,
        reviewed_by=str(model.reviewed_by) if model.reviewed_by else None,
        reviewed_at=model.reviewed_at,
        disposition_reason=model.disposition_reason,
    )


def _to_rule_config_entity(model: RuleConfigModel) -> RuleConfig:
    return RuleConfig(
        rule=model.rule,
        config=dict(model.config),
        updated_by=str(model.updated_by) if model.updated_by else None,
        updated_at=model.updated_at,
    )


def _to_verbalisation_settings_entity(
    model: VerbalisationSettingsModel,
) -> VerbalisationSettings:
    return VerbalisationSettings(
        engagement_id=str(model.engagement_id),
        llm_verbalisation_enabled=model.llm_verbalisation_enabled,
        enabled_by=str(model.enabled_by) if model.enabled_by else None,
        enabled_at=model.enabled_at,
        eval_pending=model.eval_pending,
        updated_at=model.updated_at,
    )


class PostgresVerbalisationSettingsRepository:
    """``VerbalisationSettingsRepository`` backed by
    ``risk.verbalisation_settings`` — one row per engagement, upserted on
    change. Every upsert sets ``eval_pending`` true, flagging that the
    standing eval must re-run under the new setting."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, engagement_id: str) -> VerbalisationSettings | None:
        result = await self._session.execute(
            select(VerbalisationSettingsModel).where(
                VerbalisationSettingsModel.engagement_id == engagement_id
            )
        )
        model = result.scalars().one_or_none()
        return _to_verbalisation_settings_entity(model) if model is not None else None

    async def upsert(
        self,
        *,
        engagement_id: str,
        llm_verbalisation_enabled: bool,
        enabled_by: str,
    ) -> VerbalisationSettings:
        now = datetime.now(UTC)
        stmt = (
            insert(VerbalisationSettingsModel)
            .values(
                engagement_id=uuid.UUID(engagement_id),
                llm_verbalisation_enabled=llm_verbalisation_enabled,
                enabled_by=uuid.UUID(enabled_by),
                enabled_at=now,
                eval_pending=True,
            )
            .on_conflict_do_update(
                index_elements=["engagement_id"],
                set_={
                    "llm_verbalisation_enabled": llm_verbalisation_enabled,
                    "enabled_by": uuid.UUID(enabled_by),
                    "enabled_at": now,
                    "eval_pending": True,
                    "updated_at": now,
                },
            )
            .returning(VerbalisationSettingsModel)
        )
        result = await self._session.execute(stmt)
        model = result.scalars().one()
        await self._session.flush()
        return _to_verbalisation_settings_entity(model)


class PostgresTransactionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        # Domain entities carry string UUIDs; the ORM columns are UUID(as_uuid=True). Passing a
        # raw string through on a multi-row INSERT...RETURNING breaks SQLAlchemy's
        # insertmanyvalues sentinel matching (it can't reconcile the string it sent with the
        # uuid.UUID postgres/asyncpg hands back), raising InvalidRequestError at flush time —
        # converting here, at the persistence boundary, is the same fix `update_disposition`
        # already applies to `reviewed_by`.
        models = [
            TransactionModel(
                id=uuid.UUID(t.id),
                engagement_id=uuid.UUID(t.engagement_id),
                source_system=t.source_system,
                amount=t.amount,
                currency=t.currency,
                transaction_date=t.transaction_date,
                raw_payload=t.raw_payload,
                created_by=uuid.UUID(t.created_by),
            )
            for t in transactions
        ]
        self._session.add_all(models)
        await self._session.flush()
        for model in models:
            await self._session.refresh(model)
        return [_to_transaction_entity(m) for m in models]

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        result = await self._session.execute(
            select(TransactionModel).where(TransactionModel.engagement_id == engagement_id)
        )
        return [_to_transaction_entity(m) for m in result.scalars().all()]


class PostgresAnomalyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bulk_create(self, anomalies: list[Anomaly]) -> list[Anomaly]:
        # Same string-vs-uuid.UUID sentinel-matching fix as
        # PostgresTransactionRepository.bulk_create.
        models = [
            AnomalyModel(
                id=uuid.UUID(a.id),
                engagement_id=uuid.UUID(a.engagement_id),
                transaction_id=uuid.UUID(a.transaction_id) if a.transaction_id else None,
                anomaly_type=a.anomaly_type.value,
                severity=a.severity.value,
                status=a.status.value,
                details=a.details,
            )
            for a in anomalies
        ]
        self._session.add_all(models)
        await self._session.flush()
        for model in models:
            await self._session.refresh(model)
        return [_to_anomaly_entity(m) for m in models]

    async def list_for_engagement(self, engagement_id: str) -> list[Anomaly]:
        result = await self._session.execute(
            select(AnomalyModel).where(AnomalyModel.engagement_id == engagement_id)
        )
        return [_to_anomaly_entity(m) for m in result.scalars().all()]

    async def get(self, anomaly_id: str) -> Anomaly | None:
        result = await self._session.execute(
            select(AnomalyModel).where(AnomalyModel.id == anomaly_id)
        )
        model = result.scalars().first()
        return _to_anomaly_entity(model) if model else None

    async def list_open_by_type_for_engagement(
        self, *, engagement_id: str, anomaly_type: AnomalyType
    ) -> list[Anomaly]:
        result = await self._session.execute(
            select(AnomalyModel).where(
                AnomalyModel.engagement_id == engagement_id,
                AnomalyModel.anomaly_type == anomaly_type.value,
                AnomalyModel.status == AnomalyStatus.OPEN.value,
            )
        )
        return [_to_anomaly_entity(m) for m in result.scalars().all()]

    async def update_disposition(
        self,
        *,
        anomaly_id: str,
        status: AnomalyStatus,
        reviewed_by: str,
        reviewed_at: datetime,
        disposition_reason: str | None = None,
    ) -> None:
        result = await self._session.execute(
            select(AnomalyModel).where(AnomalyModel.id == anomaly_id)
        )
        model = result.scalar_one()
        model.status = status.value
        model.reviewed_by = uuid.UUID(reviewed_by)
        model.reviewed_at = reviewed_at
        model.disposition_reason = disposition_reason
        await self._session.flush()


class PostgresRiskScoreRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bulk_upsert(self, scores: list[RiskScore]) -> list[RiskScore]:
        if not scores:
            return []
        # Same string-vs-uuid.UUID sentinel-matching fix as
        # PostgresTransactionRepository.bulk_create.
        insert_stmt = insert(RiskScoreModel).values(
            [
                {
                    "id": uuid.UUID(s.id),
                    "engagement_id": uuid.UUID(s.engagement_id),
                    "subject_type": s.subject_type,
                    "subject_id": uuid.UUID(s.subject_id),
                    "score": s.score,
                    "score_version": s.score_version,
                    "contributing_factors": s.contributing_factors,
                }
                for s in scores
            ]
        )
        # Refreshes an existing (subject_type, subject_id, score_version) row's score/factors/
        # timestamp rather than erroring or accumulating a duplicate — the migration's own
        # unique constraint is what this upsert targets.
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=["subject_type", "subject_id", "score_version"],
            set_={
                "score": insert_stmt.excluded.score,
                "contributing_factors": insert_stmt.excluded.contributing_factors,
                "computed_at": func.now(),
            },
        ).returning(RiskScoreModel)
        result = await self._session.execute(stmt)
        await self._session.flush()
        return [_to_risk_score_entity(row) for row in result.scalars().all()]

    async def list_for_engagement(self, engagement_id: str) -> list[RiskScore]:
        result = await self._session.execute(
            select(RiskScoreModel).where(RiskScoreModel.engagement_id == engagement_id)
        )
        return [_to_risk_score_entity(m) for m in result.scalars().all()]

    async def get(self, score_id: str) -> RiskScore | None:
        result = await self._session.execute(
            select(RiskScoreModel).where(RiskScoreModel.id == uuid.UUID(score_id))
        )
        model = result.scalars().one_or_none()
        return _to_risk_score_entity(model) if model is not None else None


def _to_model_version_entity(model: ModelVersionModel) -> ModelVersion:
    return ModelVersion(
        id=str(model.id),
        version=model.version,
        weights=dict(model.weights),
        is_active=model.is_active,
        is_archived=model.is_archived,
        notes=model.notes,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
    )


class PostgresModelVersionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> list[ModelVersion]:
        result = await self._session.execute(
            select(ModelVersionModel).order_by(
                ModelVersionModel.created_at.desc(), ModelVersionModel.id.desc()
            )
        )
        return [_to_model_version_entity(m) for m in result.scalars().all()]

    async def get(self, version_id: str) -> ModelVersion | None:
        result = await self._session.execute(
            select(ModelVersionModel).where(ModelVersionModel.id == uuid.UUID(version_id))
        )
        model = result.scalars().one_or_none()
        return _to_model_version_entity(model) if model is not None else None

    async def get_active(self) -> ModelVersion | None:
        result = await self._session.execute(
            select(ModelVersionModel).where(ModelVersionModel.is_active.is_(True))
        )
        model = result.scalars().one_or_none()
        return _to_model_version_entity(model) if model is not None else None

    async def create(
        self, *, version: str, weights: dict[str, float], notes: str | None, created_by: str
    ) -> ModelVersion:
        model = ModelVersionModel(
            version=version,
            weights=weights,
            notes=notes,
            created_by=uuid.UUID(created_by),
        )
        self._session.add(model)
        await self._session.flush()
        return _to_model_version_entity(model)

    async def set_active(self, version_id: str) -> ModelVersion:
        # One statement per side, same transaction: deactivate every other
        # row, then activate this one. The partial unique index is the second
        # line of defence if two requests race.
        await self._session.execute(
            update(ModelVersionModel)
            .where(ModelVersionModel.id != uuid.UUID(version_id))
            .values(is_active=False)
        )
        await self._session.execute(
            update(ModelVersionModel)
            .where(ModelVersionModel.id == uuid.UUID(version_id))
            .values(is_active=True, is_archived=False)
        )
        await self._session.flush()
        version = await self.get(version_id)
        assert version is not None  # the row existed: get() above found it
        return version

    async def set_archived(self, version_id: str, *, archived: bool) -> ModelVersion:
        await self._session.execute(
            update(ModelVersionModel)
            .where(ModelVersionModel.id == uuid.UUID(version_id))
            .values(is_archived=archived)
        )
        await self._session.flush()
        version = await self.get(version_id)
        assert version is not None
        return version


def _to_experiment_entity(model: ExperimentRunModel) -> ExperimentRun:
    return ExperimentRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        name=model.name,
        model_name=model.model_name,
        model_version_id=str(model.model_version_id) if model.model_version_id else None,
        params=dict(model.params or {}),
        metrics={str(k): float(v) for k, v in (model.metrics or {}).items()},
        status=ExperimentStatus(model.status),
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_endpoint_entity(model: ModelEndpointModel) -> ModelEndpoint:
    return ModelEndpoint(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        name=model.name,
        model_version_id=str(model.model_version_id),
        status=EndpointStatus(model.status),
        url=model.url,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class PostgresExperimentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, run: ExperimentRun) -> ExperimentRun:
        model = ExperimentRunModel(
            id=uuid.UUID(run.id),
            engagement_id=uuid.UUID(run.engagement_id),
            name=run.name,
            model_name=run.model_name,
            model_version_id=uuid.UUID(run.model_version_id) if run.model_version_id else None,
            params=run.params,
            metrics=run.metrics,
            status=run.status.value,
            created_by=uuid.UUID(run.created_by) if run.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _to_experiment_entity(model)

    async def get(self, run_id: str) -> ExperimentRun | None:
        result = await self._session.execute(
            select(ExperimentRunModel).where(ExperimentRunModel.id == uuid.UUID(run_id))
        )
        model = result.scalars().one_or_none()
        return _to_experiment_entity(model) if model is not None else None

    async def list_for_engagement(self, engagement_id: str) -> list[ExperimentRun]:
        result = await self._session.execute(
            select(ExperimentRunModel)
            .where(ExperimentRunModel.engagement_id == uuid.UUID(engagement_id))
            .order_by(ExperimentRunModel.created_at.desc(), ExperimentRunModel.id.desc())
        )
        return [_to_experiment_entity(m) for m in result.scalars().all()]

    async def log_metrics(
        self, run_id: str, *, params: dict[str, object], metrics: dict[str, float]
    ) -> ExperimentRun:
        model = await self._require(run_id)
        model.params = {**(model.params or {}), **params}
        model.metrics = {**(model.metrics or {}), **metrics}
        await self._session.flush()
        return _to_experiment_entity(model)

    async def set_status(self, run_id: str, *, status: ExperimentStatus) -> ExperimentRun:
        model = await self._require(run_id)
        model.status = status.value
        await self._session.flush()
        return _to_experiment_entity(model)

    async def _require(self, run_id: str) -> ExperimentRunModel:
        result = await self._session.execute(
            select(ExperimentRunModel).where(ExperimentRunModel.id == uuid.UUID(run_id))
        )
        model = result.scalars().one_or_none()
        if model is None:
            raise ValueError(f"Experiment run {run_id!r} not found.")
        return model


class PostgresModelEndpointRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, endpoint: ModelEndpoint) -> ModelEndpoint:
        model = ModelEndpointModel(
            id=uuid.UUID(endpoint.id),
            engagement_id=uuid.UUID(endpoint.engagement_id),
            name=endpoint.name,
            model_version_id=uuid.UUID(endpoint.model_version_id),
            status=endpoint.status.value,
            url=endpoint.url,
            created_by=uuid.UUID(endpoint.created_by) if endpoint.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _to_endpoint_entity(model)

    async def get(self, endpoint_id: str) -> ModelEndpoint | None:
        result = await self._session.execute(
            select(ModelEndpointModel).where(ModelEndpointModel.id == uuid.UUID(endpoint_id))
        )
        model = result.scalars().one_or_none()
        return _to_endpoint_entity(model) if model is not None else None

    async def get_by_name(self, *, engagement_id: str, name: str) -> ModelEndpoint | None:
        result = await self._session.execute(
            select(ModelEndpointModel).where(
                ModelEndpointModel.engagement_id == uuid.UUID(engagement_id),
                ModelEndpointModel.name == name,
            )
        )
        model = result.scalars().one_or_none()
        return _to_endpoint_entity(model) if model is not None else None

    async def list_for_engagement(self, engagement_id: str) -> list[ModelEndpoint]:
        result = await self._session.execute(
            select(ModelEndpointModel)
            .where(ModelEndpointModel.engagement_id == uuid.UUID(engagement_id))
            .order_by(ModelEndpointModel.created_at.desc(), ModelEndpointModel.id.desc())
        )
        return [_to_endpoint_entity(m) for m in result.scalars().all()]

    async def set_status(
        self, endpoint_id: str, *, status: EndpointStatus, url: str | None
    ) -> ModelEndpoint:
        result = await self._session.execute(
            select(ModelEndpointModel).where(ModelEndpointModel.id == uuid.UUID(endpoint_id))
        )
        model = result.scalars().one_or_none()
        if model is None:
            raise ValueError(f"Model endpoint {endpoint_id!r} not found.")
        model.status = status.value
        if url is not None:
            model.url = url
        await self._session.flush()
        return _to_endpoint_entity(model)

    async def delete(self, endpoint_id: str) -> None:
        result = await self._session.execute(
            select(ModelEndpointModel).where(ModelEndpointModel.id == uuid.UUID(endpoint_id))
        )
        model = result.scalars().one_or_none()
        if model is not None:
            await self._session.delete(model)
            await self._session.flush()


class PostgresRuleConfigRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, rule: str) -> RuleConfig | None:
        result = await self._session.execute(
            select(RuleConfigModel).where(RuleConfigModel.rule == rule)
        )
        model = result.scalars().one_or_none()
        return _to_rule_config_entity(model) if model is not None else None

    async def list(self) -> list[RuleConfig]:
        result = await self._session.execute(select(RuleConfigModel).order_by(RuleConfigModel.rule))
        return [_to_rule_config_entity(m) for m in result.scalars().all()]

    async def upsert(self, *, rule: str, config: dict[str, Any], updated_by: str) -> RuleConfig:
        # One row per rule: an approval replaces the rule's overridden keys
        # (merged over any previously approved keys for other parameters of
        # the same rule, so approving the structuring floor never drops an
        # approved duplicate window).
        existing = await self.get(rule)
        merged = {**(existing.config if existing else {}), **config}
        stmt = (
            insert(RuleConfigModel)
            .values(rule=rule, config=merged, updated_by=uuid.UUID(updated_by))
            .on_conflict_do_update(
                index_elements=["rule"],
                set_={"config": merged, "updated_by": uuid.UUID(updated_by)},
            )
            .returning(RuleConfigModel)
        )
        result = await self._session.execute(stmt)
        model = result.scalars().one()
        await self._session.flush()
        return _to_rule_config_entity(model)
