"""Adapter for the ``GraphTestFindingRecorder`` port: turns a graph-test
exception into a draft finding in ``reporting.findings``.

Writes through parameterised raw SQL — the same boundary
``PostgresGraphDataSource`` already uses to read other contexts' tables —
never another context's ORM model. The finding is always a ``draft``: a
graph-test exception is evidence for a human to confirm, never a confirmed
finding by itself. INSERT on ``reporting.findings`` is granted to the app
role (see the reporting schema migration); the column-scoped UPDATE grant
that governs disposition stays with the reporting service.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class PostgresGraphTestFindingRecorder:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_finding(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
    ) -> str:
        finding_id = uuid.uuid4()
        await self._session.execute(
            text(
                "INSERT INTO reporting.findings "
                "(id, engagement_id, title, description, severity, status, created_by) "
                "VALUES (:id, :engagement_id, :title, :description, :severity, "
                "'draft', :created_by)"
            ),
            {
                "id": finding_id,
                "engagement_id": uuid.UUID(engagement_id),
                "title": title,
                "description": description,
                "severity": severity,
                "created_by": uuid.UUID(created_by),
            },
        )
        await self._session.flush()
        return str(finding_id)
