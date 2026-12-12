"""Adapter for the ``RegistryEvalLookup`` port: reads the agent service's
``agent.llm_model_versions`` and ``agent.eval_runs`` without importing any
of its code — a bounded context depends on another's *schema*, at most,
never its infrastructure classes; the same table-path-string convention
used for foreign keys and for reporting's ``PostgresEvalSummaryLookup``
applies here to plain read queries too.

Both tables grant SELECT to the app role and carry global (registry) or
engagement-member (eval runs) RLS, so these reads see exactly what the
calling user is allowed to see — a model card never leaks another
engagement's runs.

Only *standing* runs in *champion* mode are returned for publication:
ad-hoc citation-hygiene runs are a different measurement, and shadow /
canary runs measure a challenger, not the serving model — neither may be
published as the product's numbers.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.trust.domain.entities import (
    RegistryVersionRow,
    StandingRunRow,
)


def _str(value: UUID | str | None) -> str | None:
    return str(value) if value is not None else None


def _version_row(row: Any) -> RegistryVersionRow:
    return RegistryVersionRow(
        id=str(row[0]),
        alias=row[1],
        vendor_model_id=row[2],
        provider=row[3],
        status=row[4],
        alias_role=row[5],
        residency=row[6],
        eval_scores=row[7] if isinstance(row[7], dict) else None,
        eval_run_id=_str(row[8]),
        approver=_str(row[9]),
        deployed_at=row[10],
        index_pricing=row[11] if isinstance(row[11], dict) else None,
        pricing_source=row[12],
    )


def _run_row(row: Any) -> StandingRunRow:
    aggregate = row[6] if isinstance(row[6], dict) else {}
    return StandingRunRow(
        id=str(row[0]),
        engagement_id=str(row[1]),
        model_alias=row[2],
        eval_mode=row[3],
        case_count=row[4],
        pass_count=row[5],
        aggregate=aggregate,
        created_at=row[7],
    )


class PostgresRegistryEvalLookup:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_registry_versions(self) -> list[RegistryVersionRow]:
        """Every registry version, champions first per alias, newest first —
        the service picks one card per alias from this order."""
        result = await self._session.execute(
            text(
                """
                SELECT id, alias, vendor_model_id, provider, status, alias_role,
                       residency, eval_scores, eval_run_id, approver, deployed_at,
                       index_pricing, pricing_source
                FROM agent.llm_model_versions
                ORDER BY alias ASC,
                         CASE WHEN alias_role = 'champion' AND status = 'prod'
                              THEN 0 ELSE 1 END,
                         created_at DESC, id DESC
                """
            )
        )
        return [_version_row(row) for row in result.all()]

    async def latest_champion_standing_runs(self, *, engagement_id: str) -> list[StandingRunRow]:
        """The latest completed champion-mode standing run per model alias —
        one row per alias, newest first. Runs with no model alias are
        excluded: a published report must name the model it measured."""
        result = await self._session.execute(
            text(
                """
                SELECT DISTINCT ON (COALESCE(aggregate ->> 'model_alias', model_alias))
                       id, engagement_id, model_alias, aggregate ->> 'eval_mode',
                       case_count, pass_count, aggregate, created_at
                FROM agent.eval_runs
                WHERE engagement_id = :engagement_id
                  AND aggregate ->> 'eval_kind' = 'standing'
                  AND COALESCE(aggregate ->> 'eval_mode', 'champion') = 'champion'
                  AND COALESCE(aggregate ->> 'model_alias', model_alias) IS NOT NULL
                ORDER BY COALESCE(aggregate ->> 'model_alias', model_alias),
                         created_at DESC, id DESC
                """
            ),
            {"engagement_id": engagement_id},
        )
        rows = [_run_row(row) for row in result.all()]
        return sorted(rows, key=lambda r: r.model_alias or "")

    async def latest_champion_standing_run(
        self, *, engagement_id: str, model_alias: str
    ) -> StandingRunRow | None:
        result = await self._session.execute(
            text(
                """
                SELECT id, engagement_id, model_alias, aggregate ->> 'eval_mode',
                       case_count, pass_count, aggregate, created_at
                FROM agent.eval_runs
                WHERE engagement_id = :engagement_id
                  AND aggregate ->> 'eval_kind' = 'standing'
                  AND COALESCE(aggregate ->> 'eval_mode', 'champion') = 'champion'
                  AND COALESCE(aggregate ->> 'model_alias', model_alias) = :model_alias
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """
            ),
            {"engagement_id": engagement_id, "model_alias": model_alias},
        )
        row = result.first()
        return _run_row(row) if row is not None else None
