"""Repository port for the Audit Trail context.

Deliberately just ``create`` and ``list_for_engagement`` — no ``update`` or ``delete`` method
exists on this port at all. That's not an oversight to fill in later; it's the application-layer
half of the append-only guarantee (the database-level half is the migration's grant set — see
its docstring). A port with no mutation method makes "the audit trail cannot be edited" a property
the type system helps hold, not just a convention every caller has to remember.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from auditmind_api.audit_trail.domain.entities import (
    AuditEvent,
    RetentionSetting,
)


class AuditEventRepository(Protocol):
    async def create(self, event: AuditEvent) -> AuditEvent: ...

    async def list_for_engagement(
        self,
        engagement_id: str,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        subject_type: str | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]: ...

    async def list_for_verification(self, engagement_id: str) -> list[AuditEvent]:
        """Every event for the engagement, oldest first, uncapped — chain
        verification must read the whole chain, not a page of it. Called only
        by an explicit verify action, never by the list browser."""
        ...


class RetentionSettingsRepository(Protocol):
    """Persistence for the per-engagement retention setting. Unlike the
    events table this one is deliberately mutable — a setting that cannot be
    changed is not a setting — and its rows carry who changed them and when.
    """

    async def get(self, engagement_id: str) -> RetentionSetting | None: ...

    async def set(
        self, *, engagement_id: str, retain_years: int, updated_by: str
    ) -> RetentionSetting: ...


class AuditTrailMaintenanceRepository(Protocol):
    """The retention job's *only* way to delete audit events — a separate
    port from :class:`AuditEventRepository` on purpose, so the append-only
    guarantee the application port carries is not weakened by adding a
    delete method to it.

    Only ``scripts/retention_enforce.py`` uses this port, and only under a
    dedicated maintenance database role that holds the DELETE grant the
    application role deliberately does not have (see the migration's grant
    set). Application code — routers, services, the API process itself —
    never receives an implementation of this port, so no request handler can
    delete trail history. Every method is scoped to one engagement, and
    ``delete_older_than`` is only ever called after the service has written
    the truncation marker's inputs (the deleted head hash) and counted the
    rows, so the deletion is always documented by a marker event.
    """

    async def list_engagement_ids(self) -> list[str]: ...

    async def count_older_than(self, engagement_id: str, cutoff: datetime) -> int: ...

    async def latest_older_than(
        self, engagement_id: str, cutoff: datetime
    ) -> AuditEvent | None: ...

    async def latest_hashed_older_than(
        self, engagement_id: str, cutoff: datetime
    ) -> AuditEvent | None:
        """The newest expired event that carries an entry hash — the head
        the truncation marker names. The newest expired event itself may be
        a legacy (unhashed) row, which cannot anchor a chain restart: the
        remaining chain's first hashed entry links to the newest *hashed*
        expired entry, never to a legacy row."""
        ...

    async def list_older_than(self, engagement_id: str, cutoff: datetime) -> list[AuditEvent]: ...

    async def delete_older_than(self, engagement_id: str, cutoff: datetime) -> int: ...
