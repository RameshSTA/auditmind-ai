"""Postgres-backed implementation of the retention-settings repository port."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.audit_trail.domain.entities import RetentionSetting
from auditmind_api.audit_trail.infrastructure.models import RetentionSettingModel


def _to_entity(model: RetentionSettingModel) -> RetentionSetting:
    return RetentionSetting(
        engagement_id=str(model.engagement_id),
        retain_years=model.retain_years,
        is_default=False,
        updated_by=str(model.updated_by) if model.updated_by else None,
        updated_at=model.updated_at,
    )


class PostgresRetentionSettingsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, engagement_id: str) -> RetentionSetting | None:
        model = await self._session.get(RetentionSettingModel, engagement_id)
        return _to_entity(model) if model is not None else None

    async def set(
        self, *, engagement_id: str, retain_years: int, updated_by: str
    ) -> RetentionSetting:
        statement = (
            pg_insert(RetentionSettingModel)
            .values(
                engagement_id=engagement_id,
                retain_years=retain_years,
                updated_by=updated_by,
                updated_at=datetime.now(UTC),
            )
            .on_conflict_do_update(
                index_elements=["engagement_id"],
                set_={
                    "retain_years": retain_years,
                    "updated_by": updated_by,
                    "updated_at": datetime.now(UTC),
                },
            )
            .returning(RetentionSettingModel)
        )
        result = await self._session.execute(statement)
        model = result.scalar_one()
        await self._session.flush()
        return _to_entity(model)
