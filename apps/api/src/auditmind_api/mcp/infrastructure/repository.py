"""Postgres repositories for the MCP context's two stored tables."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.mcp.domain.entities import (
    ExternalMcpServer,
    ExternalMcpServerStatus,
    McpCallLogEntry,
    McpCallStatus,
)
from auditmind_api.mcp.infrastructure.models import (
    ExternalMcpServerModel,
    McpCallLogModel,
)


class PostgresExternalMcpServerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, server: ExternalMcpServer) -> ExternalMcpServer:
        model = ExternalMcpServerModel(
            id=uuid.UUID(server.id),
            name=server.name,
            url=server.url,
            status=server.status.value,
            added_by=uuid.UUID(server.added_by),
            added_at=server.added_at,
        )
        self._session.add(model)
        await self._session.flush()
        return server

    async def list_all(self) -> list[ExternalMcpServer]:
        result = await self._session.execute(
            select(ExternalMcpServerModel).order_by(ExternalMcpServerModel.added_at)
        )
        return [_to_entity(row) for row in result.scalars().all()]

    async def get(self, server_id: str) -> ExternalMcpServer | None:
        result = await self._session.execute(
            select(ExternalMcpServerModel).where(ExternalMcpServerModel.id == uuid.UUID(server_id))
        )
        row = result.scalar_one_or_none()
        return _to_entity(row) if row is not None else None

    async def set_status(self, server_id: str, status: ExternalMcpServerStatus) -> None:
        result = await self._session.execute(
            select(ExternalMcpServerModel).where(ExternalMcpServerModel.id == uuid.UUID(server_id))
        )
        row = result.scalar_one_or_none()
        if row is not None:
            row.status = status.value
            await self._session.flush()


class PostgresMcpCallLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: McpCallLogEntry) -> McpCallLogEntry:
        model = McpCallLogModel(
            id=uuid.UUID(entry.id),
            server_name=entry.server_name,
            tool_name=entry.tool_name,
            engagement_id=(uuid.UUID(entry.engagement_id) if entry.engagement_id else None),
            caller_id=uuid.UUID(entry.caller_id),
            status=entry.status.value,
            duration_ms=entry.duration_ms,
            arguments=entry.arguments,
            result_summary=entry.result_summary,
            error=entry.error,
            created_at=entry.created_at or datetime.now(),
        )
        self._session.add(model)
        await self._session.flush()
        return entry

    async def list_for_engagement(self, *, engagement_id: str, limit: int) -> list[McpCallLogEntry]:
        result = await self._session.execute(
            select(McpCallLogModel)
            .where(McpCallLogModel.engagement_id == uuid.UUID(engagement_id))
            .order_by(McpCallLogModel.created_at.desc())
            .limit(limit)
        )
        return [_log_to_entity(row) for row in result.scalars().all()]


def _to_entity(row: ExternalMcpServerModel) -> ExternalMcpServer:
    return ExternalMcpServer(
        id=str(row.id),
        name=row.name,
        url=row.url,
        status=ExternalMcpServerStatus(row.status),
        added_by=str(row.added_by),
        added_at=row.added_at,
    )


def _log_to_entity(row: McpCallLogModel) -> McpCallLogEntry:
    return McpCallLogEntry(
        id=str(row.id),
        server_name=row.server_name,
        tool_name=row.tool_name,
        engagement_id=str(row.engagement_id) if row.engagement_id else None,
        caller_id=str(row.caller_id),
        status=McpCallStatus(row.status),
        duration_ms=row.duration_ms,
        arguments=dict(row.arguments),
        result_summary=row.result_summary,
        error=row.error,
        created_at=row.created_at,
    )
