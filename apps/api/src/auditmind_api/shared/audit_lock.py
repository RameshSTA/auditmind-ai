"""Serialises audit-chain writers within one engagement.

Each audit entry's hash covers the previous entry's hash, so two concurrent writers that read the
same predecessor would fork the chain. A transaction-scoped Postgres advisory lock keyed on the
engagement makes the second writer wait until the first commits. Different engagements never
contend.

Why not ``SELECT ... FOR UPDATE`` on the latest row: that needs UPDATE privilege on
``audit_trail.events``, and the app role is deliberately append-only (SELECT, INSERT). The
row-lock version failed with "permission denied for table events" on every audited action.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def lock_audit_chain(session: AsyncSession, engagement_id: str) -> None:
    """Takes the per-engagement advisory lock; released automatically at commit or rollback."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"audit_trail:{engagement_id}"},
    )
