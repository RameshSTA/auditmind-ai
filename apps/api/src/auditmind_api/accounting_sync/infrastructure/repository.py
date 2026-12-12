"""Postgres repository for the Accounting Sync context.

ORM over this context's own ``accounting_sync`` tables only. Cross-context
reads (the Risk bridges) live in the composition root, not here — this
repository never touches another schema's tables.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.accounting_sync.domain.entities import (
    AccountingConnection,
    AccountingTokenSet,
    ConnectionStatus,
    JobKind,
    JobStatus,
    MonitoringDigest,
    MonitoringRun,
    OAuthState,
    Provider,
    ReconciliationProof,
    ResourceResult,
    SyncedRecord,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncRunStatus,
    SyncTrigger,
)
from auditmind_api.accounting_sync.infrastructure.models import (
    ConnectionModel,
    MonitoringDigestModel,
    MonitoringRunModel,
    OAuthStateModel,
    SyncedRecordModel,
    SyncJobModel,
    SyncRunModel,
    TokenModel,
)


def _uuid(value: str | None) -> uuid.UUID | None:
    return uuid.UUID(value) if value else None


def _uuid_required(value: str) -> uuid.UUID:
    return uuid.UUID(value)


def _connection_to_entity(model: ConnectionModel) -> AccountingConnection:
    return AccountingConnection(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        provider=Provider(model.provider),
        tenant_id=model.tenant_id,
        tenant_name=model.tenant_name,
        scopes=tuple(model.scopes),
        status=ConnectionStatus(model.status),
        is_demo_company=model.is_demo_company,
        is_sandbox=model.is_sandbox,
        access_token_expires_at=model.access_token_expires_at,
        refresh_token_expires_at=model.refresh_token_expires_at,
        calls_used=model.calls_used,
        calls_date=model.calls_date,
        resource_watermarks=dict(model.resource_watermarks),
        last_synced_at=model.last_synced_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _apply_connection(model: ConnectionModel, entity: AccountingConnection) -> None:
    model.engagement_id = _uuid_required(entity.engagement_id)
    model.provider = entity.provider.value
    model.tenant_id = entity.tenant_id
    model.tenant_name = entity.tenant_name
    model.scopes = list(entity.scopes)
    model.status = entity.status.value
    model.is_demo_company = entity.is_demo_company
    model.is_sandbox = entity.is_sandbox
    model.access_token_expires_at = entity.access_token_expires_at
    model.refresh_token_expires_at = entity.refresh_token_expires_at
    model.calls_used = entity.calls_used
    model.calls_date = entity.calls_date
    model.resource_watermarks = dict(entity.resource_watermarks)
    model.last_synced_at = entity.last_synced_at


def _result_to_dict(result: ResourceResult) -> dict[str, object]:
    return {
        "resource": result.resource.value,
        "provider_count": result.provider_count,
        "stored_count": result.stored_count,
        "imported_transactions": result.imported_transactions,
        "skipped_already_imported": result.skipped_already_imported,
        "error": result.error,
    }


def _result_from_dict(raw: dict[str, Any]) -> ResourceResult:
    return ResourceResult(
        resource=SyncResource(str(raw["resource"])),
        provider_count=int(raw["provider_count"]),
        stored_count=int(raw["stored_count"]),
        imported_transactions=int(raw["imported_transactions"]),
        skipped_already_imported=int(raw["skipped_already_imported"]),
        error=raw.get("error"),
    )


def _reconciliation_to_dict(proof: ReconciliationProof | None) -> dict[str, object] | None:
    if proof is None:
        return None
    return {
        "per_resource": proof.per_resource,
        "trial_balance_total_debit": (
            str(proof.trial_balance_total_debit)
            if proof.trial_balance_total_debit is not None
            else None
        ),
        "trial_balance_total_credit": (
            str(proof.trial_balance_total_credit)
            if proof.trial_balance_total_credit is not None
            else None
        ),
        "trial_balance_balanced": proof.trial_balance_balanced,
        "is_demo_company": proof.is_demo_company,
        "balanced": proof.balanced,
    }


def _reconciliation_from_dict(raw: dict[str, Any] | None) -> ReconciliationProof | None:
    if raw is None:
        return None
    debit = raw.get("trial_balance_total_debit")
    credit = raw.get("trial_balance_total_credit")
    return ReconciliationProof(
        per_resource=cast(dict[str, dict[str, object]], raw.get("per_resource", {})),
        trial_balance_total_debit=Decimal(str(debit)) if debit is not None else None,
        trial_balance_total_credit=Decimal(str(credit)) if credit is not None else None,
        trial_balance_balanced=raw.get("trial_balance_balanced"),
        is_demo_company=bool(raw.get("is_demo_company", False)),
        balanced=bool(raw.get("balanced", False)),
    )


def _sync_run_to_entity(model: SyncRunModel) -> SyncRun:
    return SyncRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        provider=Provider(model.provider),
        connection_id=str(model.connection_id),
        trigger=SyncTrigger(model.trigger),
        status=SyncRunStatus(model.status),
        resource_results=[
            _result_from_dict(r) for r in model.resource_results if isinstance(r, dict)
        ],
        reconciliation=_reconciliation_from_dict(
            model.reconciliation if isinstance(model.reconciliation, dict) else None
        ),
        error=model.error,
        triggered_by=str(model.triggered_by) if model.triggered_by else None,
        started_at=model.started_at,
        finished_at=model.finished_at,
    )


def _apply_sync_run(model: SyncRunModel, run: SyncRun) -> None:
    model.engagement_id = _uuid_required(run.engagement_id)
    model.provider = run.provider.value
    model.connection_id = _uuid_required(run.connection_id)
    model.trigger = run.trigger.value
    model.status = run.status.value
    model.resource_results = [_result_to_dict(r) for r in run.resource_results]
    model.reconciliation = _reconciliation_to_dict(run.reconciliation)
    model.error = run.error
    model.triggered_by = _uuid(run.triggered_by)
    model.started_at = run.started_at
    model.finished_at = run.finished_at


def _monitoring_run_to_entity(model: MonitoringRunModel) -> MonitoringRun:
    return MonitoringRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        provider=Provider(model.provider),
        connection_id=str(model.connection_id),
        sync_run_id=str(model.sync_run_id) if model.sync_run_id else None,
        status=SyncRunStatus(model.status),
        new_anomaly_ids=list(model.new_anomaly_ids),
        cost_of_waiting=cast(dict[str, dict[str, object]], dict(model.cost_of_waiting)),
        error=model.error,
        started_at=model.started_at,
        finished_at=model.finished_at,
    )


def _digest_to_entity(model: MonitoringDigestModel) -> MonitoringDigest:
    return MonitoringDigest(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        provider=Provider(model.provider),
        week_start=model.week_start,
        generated_at=model.generated_at,
        generated_by=str(model.generated_by) if model.generated_by else None,
        items=list(model.items),
        total_open=model.total_open,
        overflow_count=model.overflow_count,
    )


def _job_to_entity(model: SyncJobModel) -> SyncJob:
    return SyncJob(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        provider=Provider(model.provider),
        connection_id=str(model.connection_id) if model.connection_id else None,
        kind=JobKind(model.kind),
        interval_hours=model.interval_hours,
        status=JobStatus(model.status),
        next_run_at=model.next_run_at,
        retry_count=model.retry_count,
        next_attempt_at=model.next_attempt_at,
        last_error=model.last_error,
        last_run_at=model.last_run_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _apply_job(model: SyncJobModel, job: SyncJob) -> None:
    model.engagement_id = _uuid_required(job.engagement_id)
    model.provider = job.provider.value
    model.connection_id = _uuid(job.connection_id)
    model.kind = job.kind.value
    model.interval_hours = job.interval_hours
    model.status = job.status.value
    model.next_run_at = job.next_run_at
    model.retry_count = job.retry_count
    model.next_attempt_at = job.next_attempt_at
    model.last_error = job.last_error
    model.last_run_at = job.last_run_at


class PostgresAccountingSyncRepository:
    """SQLAlchemy implementation of :class:`AccountingSyncRepository`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_connection(
        self, engagement_id: str, provider: Provider
    ) -> AccountingConnection | None:
        result = await self._session.execute(
            select(ConnectionModel)
            .where(
                ConnectionModel.engagement_id == _uuid_required(engagement_id),
                ConnectionModel.provider == provider.value,
            )
            .order_by(ConnectionModel.created_at.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _connection_to_entity(model) if model is not None else None

    async def get_connection_by_tenant(
        self, tenant_id: str, provider: Provider
    ) -> AccountingConnection | None:
        result = await self._session.execute(
            select(ConnectionModel)
            .where(
                ConnectionModel.tenant_id == tenant_id,
                ConnectionModel.provider == provider.value,
            )
            .order_by(ConnectionModel.created_at.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _connection_to_entity(model) if model is not None else None

    async def upsert_connection(self, connection: AccountingConnection) -> AccountingConnection:
        existing = await self.get_connection(connection.engagement_id, connection.provider)
        if existing is not None and existing.tenant_id == connection.tenant_id:
            model = await self._session.get(ConnectionModel, _uuid_required(existing.id))
            assert model is not None
            _apply_connection(model, connection)
            await self._session.flush()
            return _connection_to_entity(model)
        model = ConnectionModel(id=_uuid_required(connection.id))
        _apply_connection(model, connection)
        self._session.add(model)
        await self._session.flush()
        return _connection_to_entity(model)

    async def update_connection(self, connection: AccountingConnection) -> AccountingConnection:
        model = await self._session.get(ConnectionModel, _uuid_required(connection.id))
        if model is None:
            raise ValueError(f"{connection.provider.value} connection {connection.id} not found.")
        _apply_connection(model, connection)
        await self._session.flush()
        return _connection_to_entity(model)

    async def get_tokens(self, connection_id: str) -> AccountingTokenSet | None:
        model = await self._session.get(TokenModel, _uuid_required(connection_id))
        if model is None:
            return None
        return AccountingTokenSet(
            connection_id=str(model.connection_id),
            access_token_ciphertext=model.access_token_ciphertext,
            refresh_token_ciphertext=model.refresh_token_ciphertext,
            access_token_expires_at=model.access_token_expires_at,
            refresh_token_expires_at=model.refresh_token_expires_at,
        )

    async def store_tokens(self, tokens: AccountingTokenSet) -> None:
        model = await self._session.get(TokenModel, _uuid_required(tokens.connection_id))
        if model is None:
            model = TokenModel(connection_id=_uuid_required(tokens.connection_id))
            self._session.add(model)
        model.access_token_ciphertext = tokens.access_token_ciphertext
        model.refresh_token_ciphertext = tokens.refresh_token_ciphertext
        model.access_token_expires_at = tokens.access_token_expires_at
        model.refresh_token_expires_at = tokens.refresh_token_expires_at
        await self._session.flush()

    async def delete_tokens(self, connection_id: str) -> None:
        model = await self._session.get(TokenModel, _uuid_required(connection_id))
        if model is not None:
            await self._session.delete(model)
            await self._session.flush()

    async def create_oauth_state(self, state: OAuthState) -> OAuthState:
        model = OAuthStateModel(
            state=state.state,
            engagement_id=_uuid_required(state.engagement_id),
            provider=state.provider.value,
            actor_id=_uuid_required(state.actor_id),
            code_verifier=state.code_verifier,
            expires_at=state.expires_at,
            used=state.used,
        )
        self._session.add(model)
        await self._session.flush()
        return state

    async def get_oauth_state(self, state: str) -> OAuthState | None:
        model = await self._session.get(OAuthStateModel, state)
        if model is None:
            return None
        return OAuthState(
            state=model.state,
            engagement_id=str(model.engagement_id),
            provider=Provider(model.provider),
            actor_id=str(model.actor_id),
            code_verifier=model.code_verifier,
            expires_at=model.expires_at,
            used=model.used,
            created_at=model.created_at,
        )

    async def mark_oauth_state_used(self, state: str) -> None:
        model = await self._session.get(OAuthStateModel, state)
        if model is not None:
            model.used = True
            await self._session.flush()

    async def create_sync_run(self, run: SyncRun) -> SyncRun:
        model = SyncRunModel(id=_uuid_required(run.id))
        _apply_sync_run(model, run)
        self._session.add(model)
        await self._session.flush()
        return _sync_run_to_entity(model)

    async def update_sync_run(self, run: SyncRun) -> SyncRun:
        model = await self._session.get(SyncRunModel, _uuid_required(run.id))
        if model is None:
            raise ValueError(f"Sync run {run.id} not found.")
        _apply_sync_run(model, run)
        await self._session.flush()
        return _sync_run_to_entity(model)

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        model = await self._session.get(SyncRunModel, _uuid_required(run_id))
        return _sync_run_to_entity(model) if model is not None else None

    async def list_sync_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[SyncRun]:
        result = await self._session.execute(
            select(SyncRunModel)
            .where(
                SyncRunModel.engagement_id == _uuid_required(engagement_id),
                SyncRunModel.provider == provider.value,
            )
            .order_by(SyncRunModel.started_at.desc())
            .limit(limit)
        )
        return [_sync_run_to_entity(m) for m in result.scalars().all()]

    async def upsert_synced_records(self, records: list[SyncedRecord]) -> list[SyncedRecord]:
        if not records:
            return []
        values = [
            {
                "id": _uuid_required(r.id),
                "engagement_id": _uuid_required(r.engagement_id),
                "provider": r.provider.value,
                "connection_id": _uuid_required(r.connection_id),
                "resource": r.resource.value,
                "provider_id": r.provider_id,
                "updated_at_provider": r.updated_at_provider,
                "payload": dict(r.payload),
                "sync_run_id": _uuid(r.sync_run_id),
            }
            for r in records
        ]
        stmt = pg_insert(SyncedRecordModel).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["connection_id", "resource", "provider_id"],
            set_={
                "updated_at_provider": stmt.excluded.updated_at_provider,
                "payload": stmt.excluded.payload,
                "sync_run_id": stmt.excluded.sync_run_id,
            },
        )
        await self._session.execute(stmt)
        await self._session.flush()
        return records

    async def create_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        model = MonitoringRunModel(id=_uuid_required(run.id))
        model.engagement_id = _uuid_required(run.engagement_id)
        model.provider = run.provider.value
        model.connection_id = _uuid_required(run.connection_id)
        model.sync_run_id = _uuid(run.sync_run_id)
        model.status = run.status.value
        model.new_anomaly_ids = list(run.new_anomaly_ids)
        model.cost_of_waiting = {k: dict(v) for k, v in run.cost_of_waiting.items()}
        model.error = run.error
        model.started_at = run.started_at
        model.finished_at = run.finished_at
        self._session.add(model)
        await self._session.flush()
        return _monitoring_run_to_entity(model)

    async def update_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        model = await self._session.get(MonitoringRunModel, _uuid_required(run.id))
        if model is None:
            raise ValueError(f"Monitoring run {run.id} not found.")
        model.status = run.status.value
        model.new_anomaly_ids = list(run.new_anomaly_ids)
        model.cost_of_waiting = {k: dict(v) for k, v in run.cost_of_waiting.items()}
        model.error = run.error
        model.finished_at = run.finished_at
        await self._session.flush()
        return _monitoring_run_to_entity(model)

    async def list_monitoring_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringRun]:
        result = await self._session.execute(
            select(MonitoringRunModel)
            .where(
                MonitoringRunModel.engagement_id == _uuid_required(engagement_id),
                MonitoringRunModel.provider == provider.value,
            )
            .order_by(MonitoringRunModel.started_at.desc())
            .limit(limit)
        )
        return [_monitoring_run_to_entity(m) for m in result.scalars().all()]

    async def list_monitoring_anomaly_ids_since(
        self, *, engagement_id: str, provider: Provider, since: datetime | None
    ) -> list[str]:
        query = select(MonitoringRunModel).where(
            MonitoringRunModel.engagement_id == _uuid_required(engagement_id),
            MonitoringRunModel.provider == provider.value,
        )
        if since is not None:
            query = query.where(MonitoringRunModel.started_at >= since)
        result = await self._session.execute(query.order_by(MonitoringRunModel.started_at.desc()))
        ids: list[str] = []
        for run in result.scalars().all():
            ids.extend(run.new_anomaly_ids)
        return ids

    async def create_digest(self, digest: MonitoringDigest) -> MonitoringDigest:
        model = MonitoringDigestModel(id=_uuid_required(digest.id))
        model.engagement_id = _uuid_required(digest.engagement_id)
        model.provider = digest.provider.value
        model.week_start = digest.week_start
        model.generated_at = digest.generated_at or datetime.now(UTC)
        model.generated_by = _uuid(digest.generated_by)
        model.items = list(digest.items)
        model.total_open = digest.total_open
        model.overflow_count = digest.overflow_count
        self._session.add(model)
        await self._session.flush()
        return _digest_to_entity(model)

    async def list_digests(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringDigest]:
        result = await self._session.execute(
            select(MonitoringDigestModel)
            .where(
                MonitoringDigestModel.engagement_id == _uuid_required(engagement_id),
                MonitoringDigestModel.provider == provider.value,
            )
            .order_by(MonitoringDigestModel.generated_at.desc())
            .limit(limit)
        )
        return [_digest_to_entity(m) for m in result.scalars().all()]

    async def latest_digest(
        self, engagement_id: str, provider: Provider
    ) -> MonitoringDigest | None:
        digests = await self.list_digests(engagement_id=engagement_id, provider=provider, limit=1)
        return digests[0] if digests else None

    async def create_job(self, job: SyncJob) -> SyncJob:
        model = SyncJobModel(id=_uuid_required(job.id))
        _apply_job(model, job)
        self._session.add(model)
        await self._session.flush()
        return _job_to_entity(model)

    async def update_job(self, job: SyncJob) -> SyncJob:
        model = await self._session.get(SyncJobModel, _uuid_required(job.id))
        if model is None:
            raise ValueError(f"Sync job {job.id} not found.")
        _apply_job(model, job)
        await self._session.flush()
        return _job_to_entity(model)

    async def list_jobs(
        self, *, engagement_id: str, provider: Provider | None = None
    ) -> list[SyncJob]:
        conditions = [SyncJobModel.engagement_id == _uuid_required(engagement_id)]
        if provider is not None:
            conditions.append(SyncJobModel.provider == provider.value)
        result = await self._session.execute(
            select(SyncJobModel).where(*conditions).order_by(SyncJobModel.created_at.asc())
        )
        return [_job_to_entity(m) for m in result.scalars().all()]

    async def list_due_jobs(
        self, *, now: datetime, engagement_id: str | None = None
    ) -> list[SyncJob]:
        conditions = [
            SyncJobModel.status == JobStatus.PENDING.value,
            or_(
                SyncJobModel.next_attempt_at <= now,
                (SyncJobModel.next_attempt_at.is_(None) & (SyncJobModel.next_run_at <= now)),
            ),
        ]
        if engagement_id is not None:
            conditions.append(SyncJobModel.engagement_id == _uuid_required(engagement_id))
        result = await self._session.execute(select(SyncJobModel).where(*conditions))
        return [_job_to_entity(m) for m in result.scalars().all()]

    async def get_or_create_pending_job(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        connection_id: str | None,
        kind: JobKind,
        now: datetime,
    ) -> SyncJob:
        result = await self._session.execute(
            select(SyncJobModel).where(
                SyncJobModel.engagement_id == _uuid_required(engagement_id),
                SyncJobModel.provider == provider.value,
                SyncJobModel.connection_id == _uuid(connection_id)
                if connection_id is not None
                else SyncJobModel.connection_id.is_(None),
                SyncJobModel.kind == kind.value,
                SyncJobModel.status == JobStatus.PENDING.value,
            )
        )
        model = result.scalars().first()
        if model is not None:
            return _job_to_entity(model)
        job = SyncJob(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            provider=provider,
            connection_id=connection_id,
            kind=kind,
            interval_hours=0,  # one-off, not recurring
            status=JobStatus.PENDING,
            next_run_at=now,
        )
        return await self.create_job(job)
