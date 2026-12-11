"""Application service for the Audit Trail context. No SQL, no HTTP — only coordination of the
port, the same pattern every prior context's service established."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from auditmind_api.audit_trail.application.verification import verify_chain
from auditmind_api.audit_trail.domain.entities import (
    DEFAULT_RETENTION_YEARS,
    MAX_RETENTION_YEARS,
    MIN_RETENTION_YEARS,
    RETENTION_TRUNCATED_ACTION,
    ActorType,
    AuditEvent,
    ChainVerification,
    RetentionEnforcementResult,
    RetentionSetting,
)
from auditmind_api.audit_trail.domain.ports import (
    AuditEventRepository,
    AuditTrailMaintenanceRepository,
    RetentionSettingsRepository,
)
from auditmind_api.shared.errors import ValidationError


def _years_ago(now: datetime, years: int) -> datetime:
    """The instant exactly ``years`` calendar years before ``now`` — the
    retention cutoff. ``replace(year=...)`` fails on 29 February in a
    non-leap target year, so that one day clamps to 28 February rather than
    crashing a scheduled job once every four years."""
    try:
        return now.replace(year=now.year - years)
    except ValueError:
        return now.replace(year=now.year - years, day=28)


class AuditTrailService:
    def __init__(
        self,
        event_repository: AuditEventRepository,
        retention_repository: RetentionSettingsRepository | None = None,
        maintenance_repository: AuditTrailMaintenanceRepository | None = None,
    ) -> None:
        self._events = event_repository
        # Optional only so the pre-retention unit tests keep constructing this
        # service with one argument — the FastAPI dependency always passes a
        # real repository, and the retention methods refuse to run without one
        # rather than silently returning a default.
        self._retention = retention_repository
        # Optional for the same reason, and narrower: only the retention CLI
        # ever passes a maintenance repository — the API process never does,
        # so no request handler can delete trail history.
        self._maintenance = maintenance_repository

    async def record_event(
        self,
        *,
        engagement_id: str,
        actor_type: ActorType,
        action: str,
        subject_type: str,
        actor_id: str | None = None,
        subject_id: str | None = None,
        before_state: dict[str, Any] | None = None,
        after_state: dict[str, Any] | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            before_state=before_state,
            after_state=after_state,
            occurred_at=datetime.now(UTC),
        )
        return await self._events.create(event)

    async def list_events(
        self,
        engagement_id: str,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        subject_type: str | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]:
        """Newest first. The filters are exact matches — an audit browser
        narrows to one action, one actor, or one subject type, never a
        free-text search over the trail."""
        return await self._events.list_for_engagement(
            engagement_id,
            action=action,
            actor_id=actor_id,
            subject_type=subject_type,
            limit=limit,
        )

    async def verify_chain(self, engagement_id: str) -> ChainVerification:
        """Re-computes the engagement's hash chain from the stored events,
        oldest first, and reports intact or broken. A broken chain names the
        first entry that fails and why; legacy (unhashed) entries are
        reported separately and do not count as broken."""
        events = await self._events.list_for_verification(engagement_id)
        return verify_chain(events)

    async def get_retention(self, engagement_id: str) -> RetentionSetting:
        """The engagement's retention setting — the persisted value when one
        exists, else the 7-year default (``is_default=True``)."""
        if self._retention is None:
            return RetentionSetting(
                engagement_id=engagement_id,
                retain_years=DEFAULT_RETENTION_YEARS,
                is_default=True,
            )
        stored = await self._retention.get(engagement_id)
        if stored is None:
            return RetentionSetting(
                engagement_id=engagement_id,
                retain_years=DEFAULT_RETENTION_YEARS,
                is_default=True,
            )
        return stored

    async def set_retention(
        self, *, engagement_id: str, retain_years: int, updated_by: str
    ) -> RetentionSetting:
        """Sets the engagement's retention period (1–10 years). The setting
        is persisted and records who changed it; it does not itself delete
        anything — deletion is ``scripts/retention_enforce.py``'s job, which
        reads this setting as its source of truth."""
        if self._retention is None:
            raise ValidationError(
                "The retention settings repository is not configured for this service."
            )
        if not MIN_RETENTION_YEARS <= retain_years <= MAX_RETENTION_YEARS:
            raise ValidationError(
                f"retain_years must be between {MIN_RETENTION_YEARS} and " f"{MAX_RETENTION_YEARS}."
            )
        return await self._retention.set(
            engagement_id=engagement_id, retain_years=retain_years, updated_by=updated_by
        )

    async def enforce_retention(
        self, *, engagement_id: str, dry_run: bool
    ) -> RetentionEnforcementResult:
        """Deletes one engagement's audit events older than its retention
        setting (default 7 years) — the enforcement half of the retention
        setting, run only by ``scripts/retention_enforce.py`` under the
        maintenance database role. A dry run counts and deletes nothing.

        The deletion is documented, not silent: when rows are deleted the
        run writes a ``audit.retention_truncated`` marker event (actor
        ``system``) naming the deleted count, the cutoff, and the newest
        deleted entry's hash, so chain verification can tell this documented
        deletion from tampering. The marker itself is hash-chained from the
        newest remaining event, exactly like any other event. The caller
        owns the transaction — the CLI commits after each engagement, so a
        failure part-way through leaves earlier engagements enforced and
        later ones untouched, never a half-deleted engagement.
        """
        if self._maintenance is None:
            raise ValidationError(
                "The retention maintenance repository is not configured for "
                "this service — enforcement runs only from the retention CLI."
            )
        setting = await self.get_retention(engagement_id)
        cutoff = _years_ago(datetime.now(UTC), setting.retain_years)
        expired = await self._maintenance.count_older_than(engagement_id, cutoff)
        if dry_run or expired == 0:
            return RetentionEnforcementResult(
                engagement_id=engagement_id,
                retain_years=setting.retain_years,
                cutoff=cutoff,
                expired_count=expired,
                deleted_count=0,
                truncated=False,
            )
        head = await self._maintenance.latest_hashed_older_than(engagement_id, cutoff)
        deleted = await self._maintenance.delete_older_than(engagement_id, cutoff)
        await self.record_event(
            engagement_id=engagement_id,
            actor_type=ActorType.SYSTEM,
            action=RETENTION_TRUNCATED_ACTION,
            subject_type="retention",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "deleted_count": deleted,
                "cutoff": cutoff.isoformat(),
                "retain_years": setting.retain_years,
                "deleted_head_hash": head.entry_hash if head is not None else None,
            },
        )
        return RetentionEnforcementResult(
            engagement_id=engagement_id,
            retain_years=setting.retain_years,
            cutoff=cutoff,
            expired_count=expired,
            deleted_count=deleted,
            truncated=True,
        )
