"""Adapter for the ``EvalSummaryLookup`` port: reads the agent service's
``agent.eval_runs`` without importing any of its code — a bounded context
depends on another's *schema*, at most, never its infrastructure classes;
the same table-path-string convention used for foreign keys in
``reporting/infrastructure/models.py`` applies here to a plain read query
too (see ``chunk_lookup.py`` for the established pattern).

Only the latest *standing* eval run is returned (``aggregate->>'eval_kind' =
'standing'``) — ad-hoc citation-hygiene runs are a different measurement
and must never be presented as the standing numbers.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.shared.optional_schema import read_if_schema_present


class PostgresEvalSummaryLookup:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_latest_eval_summary(self, engagement_id: str) -> dict[str, Any] | None:
        # The agent schema belongs to a separate deployable and may be absent; that must read as
        # "no standing eval yet", never abort the report-generation transaction.
        return await read_if_schema_present(
            self._session, lambda: self._read(engagement_id), default=None
        )

    async def _read(self, engagement_id: str) -> dict[str, Any] | None:
        result = await self._session.execute(
            text(
                """
                SELECT id, created_at, case_count, pass_count, aggregate
                FROM agent.eval_runs
                WHERE engagement_id = :engagement_id
                  AND aggregate ->> 'eval_kind' = 'standing'
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """
            ),
            {"engagement_id": engagement_id},
        )
        row = result.first()
        if row is None:
            return None
        return {
            "run_id": str(row[0]),
            "created_at": row[1].isoformat() if row[1] is not None else None,
            "case_count": row[2],
            "pass_count": row[3],
            "aggregate": row[4] if isinstance(row[4], dict) else {},
        }
