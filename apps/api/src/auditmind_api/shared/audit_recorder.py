"""Shared Postgres audit-trail recorder (Phase 0 dedup).

One implementation of the ``AuditTrailRecorder`` port every bounded context
uses, writing to ``audit_trail.events`` with raw SQL against the table-path
string — never importing ``audit_trail``'s ORM model, so no context depends on
another context's internals.

History: ``reporting``, ``risk`` and ``investigations`` each carried their own
copy of this class, differing only in the module docstring. That duplication
was originally deliberate (keep each context's dependency graph free of a
cross-context import), but it is not needed: this module lives in ``shared/``,
the cross-cutting kernel every layer may import (the same role
``shared/orm_base.py`` already plays for every context's models), and it
imports nothing from any bounded context — the raw-SQL boundary is what made
the per-context copies safe, and it is preserved here unchanged. The
per-context ``infrastructure/audit_recorder.py`` modules remain as thin
re-exports so existing import paths keep working.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.shared.audit_lock import lock_audit_chain
from auditmind_api.shared.hash_chain import GENESIS_PREV_HASH, compute_entry_hash


class PostgresAuditTrailRecorder:
    """Writes audit events to ``audit_trail.events`` (append-only).

    Every insert is hash-chained to the engagement's previous entry (same
    ``shared/hash_chain.py`` computation the audit-trail repository uses, so
    both writers produce one verifiable chain). The advisory lock (``audit_lock``) around the
    read of the latest hashed entry serializes concurrent writers in the same
    engagement; ``occurred_at`` is set client-side so the hash covers the
    exact timestamp stored, rather than a server default the writer could
    not have hashed.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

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
    ) -> None:
        occurred_at = datetime.now(UTC)
        await lock_audit_chain(self._session, engagement_id)
        latest = (
            await self._session.execute(
                text(
                    "SELECT entry_hash FROM audit_trail.events "
                    "WHERE engagement_id = :engagement_id "
                    "  AND entry_hash IS NOT NULL "
                    "ORDER BY occurred_at DESC, id DESC LIMIT 1"
                ),
                {"engagement_id": engagement_id},
            )
        ).scalar_one_or_none()
        prev_hash = latest if latest is not None else GENESIS_PREV_HASH
        entry_hash = compute_entry_hash(
            prev_hash=prev_hash,
            engagement_id=engagement_id,
            actor_type="human",
            actor_id=actor_id,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            before_state=before_state,
            after_state=after_state,
            occurred_at=occurred_at,
        )
        await self._session.execute(
            text(
                "INSERT INTO audit_trail.events "
                "(engagement_id, actor_type, actor_id, action, subject_type, subject_id, "
                " before_state, after_state, occurred_at, prev_hash, entry_hash) "
                "VALUES (:engagement_id, 'human', :actor_id, :action, :subject_type, :subject_id, "
                "        :before_state, :after_state, :occurred_at, :prev_hash, :entry_hash)"
            ),
            {
                "engagement_id": engagement_id,
                "actor_id": actor_id,
                "action": action,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "before_state": json.dumps(before_state) if before_state is not None else None,
                "after_state": json.dumps(after_state) if after_state is not None else None,
                "occurred_at": occurred_at,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
            },
        )
