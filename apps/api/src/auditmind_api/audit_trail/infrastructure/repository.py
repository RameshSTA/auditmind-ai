"""Postgres-backed implementation of the audit-event repository port."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.audit_trail.domain.entities import ActorType, AuditEvent
from auditmind_api.audit_trail.infrastructure.models import AuditEventModel
from auditmind_api.shared.audit_lock import lock_audit_chain
from auditmind_api.shared.hash_chain import GENESIS_PREV_HASH, compute_entry_hash


def _to_entity(model: AuditEventModel) -> AuditEvent:
    return AuditEvent(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        actor_type=ActorType(model.actor_type),
        actor_id=str(model.actor_id) if model.actor_id else None,
        action=model.action,
        subject_type=model.subject_type,
        subject_id=str(model.subject_id) if model.subject_id else None,
        before_state=model.before_state,
        after_state=model.after_state,
        occurred_at=model.occurred_at,
        prev_hash=model.prev_hash,
        entry_hash=model.entry_hash,
    )


class PostgresAuditEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _latest_entry_hash(self, engagement_id: str) -> str:
        """The latest *hashed* entry's hash for this engagement, or the
        genesis hash when the engagement has no hashed entries yet. The
        per-engagement advisory lock serializes concurrent writers in the
        same engagement — without it, two simultaneous inserts could read
        the same predecessor and fork the chain. Different engagements never
        contend. (A ``FOR UPDATE`` row lock would need UPDATE privilege, which
        the append-only app role deliberately does not have.)"""
        await lock_audit_chain(self._session, engagement_id)
        latest = (
            await self._session.execute(
                select(AuditEventModel.entry_hash)
                .where(
                    AuditEventModel.engagement_id == engagement_id,
                    AuditEventModel.entry_hash.is_not(None),
                )
                .order_by(AuditEventModel.occurred_at.desc(), AuditEventModel.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return latest if latest is not None else GENESIS_PREV_HASH

    async def create(self, event: AuditEvent) -> AuditEvent:
        prev_hash = await self._latest_entry_hash(event.engagement_id)
        entry_hash = compute_entry_hash(
            prev_hash=prev_hash,
            engagement_id=event.engagement_id,
            actor_type=event.actor_type.value,
            actor_id=event.actor_id,
            action=event.action,
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            before_state=event.before_state,
            after_state=event.after_state,
            occurred_at=event.occurred_at,
        )
        model = AuditEventModel(
            id=event.id,
            engagement_id=event.engagement_id,
            actor_type=event.actor_type.value,
            actor_id=event.actor_id,
            action=event.action,
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            before_state=event.before_state,
            after_state=event.after_state,
            occurred_at=event.occurred_at,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_entity(model)

    async def list_for_engagement(
        self,
        engagement_id: str,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        subject_type: str | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]:
        """Newest first — an audit browser reads the latest events first.
        All filters are exact matches on the stored columns; ``limit`` caps
        the read so a browser cannot accidentally pull an engagement's whole
        history into one response."""
        query = (
            select(AuditEventModel)
            .where(AuditEventModel.engagement_id == engagement_id)
            .order_by(AuditEventModel.occurred_at.desc(), AuditEventModel.id.desc())
            .limit(limit)
        )
        if action is not None:
            query = query.where(AuditEventModel.action == action)
        if actor_id is not None:
            query = query.where(AuditEventModel.actor_id == actor_id)
        if subject_type is not None:
            query = query.where(AuditEventModel.subject_type == subject_type)
        result = await self._session.execute(query)
        return [_to_entity(m) for m in result.scalars().all()]

    async def list_for_verification(self, engagement_id: str) -> list[AuditEvent]:
        """The engagement's whole history, oldest first — chain verification
        must see every entry in chronological order. Uncapped by design;
        called only by an explicit verify action."""
        result = await self._session.execute(
            select(AuditEventModel)
            .where(AuditEventModel.engagement_id == engagement_id)
            .order_by(AuditEventModel.occurred_at.asc(), AuditEventModel.id.asc())
        )
        return [_to_entity(m) for m in result.scalars().all()]


class PostgresAuditTrailMaintenanceRepository:
    """Postgres implementation of the maintenance-only port (see
    ``domain/ports.py``) — the retention job's delete path. Used solely by
    ``scripts/retention_enforce.py`` under the maintenance database role;
    the API process never constructs this class."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_engagement_ids(self) -> list[str]:
        result = await self._session.execute(select(AuditEventModel.engagement_id).distinct())
        return [str(row[0]) for row in result.all()]

    async def count_older_than(self, engagement_id: str, cutoff: datetime) -> int:
        result = await self._session.execute(
            select(func.count())
            .select_from(AuditEventModel)
            .where(
                AuditEventModel.engagement_id == engagement_id,
                AuditEventModel.occurred_at < cutoff,
            )
        )
        return int(result.scalar_one())

    async def latest_older_than(self, engagement_id: str, cutoff: datetime) -> AuditEvent | None:
        result = await self._session.execute(
            select(AuditEventModel)
            .where(
                AuditEventModel.engagement_id == engagement_id,
                AuditEventModel.occurred_at < cutoff,
            )
            .order_by(AuditEventModel.occurred_at.desc(), AuditEventModel.id.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _to_entity(model) if model is not None else None

    async def latest_hashed_older_than(
        self, engagement_id: str, cutoff: datetime
    ) -> AuditEvent | None:
        result = await self._session.execute(
            select(AuditEventModel)
            .where(
                AuditEventModel.engagement_id == engagement_id,
                AuditEventModel.occurred_at < cutoff,
                AuditEventModel.entry_hash.is_not(None),
            )
            .order_by(AuditEventModel.occurred_at.desc(), AuditEventModel.id.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _to_entity(model) if model is not None else None

    async def list_older_than(self, engagement_id: str, cutoff: datetime) -> list[AuditEvent]:
        result = await self._session.execute(
            select(AuditEventModel)
            .where(
                AuditEventModel.engagement_id == engagement_id,
                AuditEventModel.occurred_at < cutoff,
            )
            .order_by(AuditEventModel.occurred_at.asc(), AuditEventModel.id.asc())
        )
        return [_to_entity(m) for m in result.scalars().all()]

    async def delete_older_than(self, engagement_id: str, cutoff: datetime) -> int:
        # RETURNING the deleted ids (rather than reading Result.rowcount,
        # which mypy types as absent on the async Result) gives the exact
        # deleted count in one round trip.
        result = await self._session.execute(
            delete(AuditEventModel)
            .where(
                AuditEventModel.engagement_id == engagement_id,
                AuditEventModel.occurred_at < cutoff,
            )
            .returning(AuditEventModel.id)
        )
        return len(result.scalars().all())
