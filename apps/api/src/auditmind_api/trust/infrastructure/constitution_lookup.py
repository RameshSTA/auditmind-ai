"""Adapter for the ``ConstitutionLookup`` port: reads the agent service's
``agent.constitution_versions`` without importing any of its code — a
bounded context depends on another's *schema*, at most, never its
infrastructure classes; the same table-path-string convention used for
foreign keys and for reporting's ``PostgresEvalSummaryLookup`` applies
here to plain read queries too.

Only the *active* version is returned: a draft or archived version is
not the constitution buyers are promised. The table grants SELECT to
the app role and carries a global (``USING (true)``) RLS policy, so
this read sees exactly the one active row.

``enforced_by`` is the enforcement checklist from the constitution
itself (system prompt, judge, deterministic hooks, human sign-off) —
stored in the agent service's constitution module, not in the table,
so it is published here as the same constant the agent service
enforces against. It is duplicated here deliberately, with a comment
pointing at the source, rather than importing the agent service's
code: the trust context may not import another context, and this
checklist changes only when the constitution itself changes.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.trust.domain.entities import ConstitutionPublication

#: The enforcement points, stated so a reviewer can check each one
#: exists — mirrors ``CONSTITUTION_ENFORCED_BY`` in the agent service's
#: ``domain/constitution.py`` (the single source of truth for the text).
CONSTITUTION_ENFORCED_BY: tuple[str, ...] = (
    "System prompt — the active constitution text is prepended to " "every agent system prompt.",
    "Judge — the citation verifier re-checks every cited span, and the "
    "evaluation node scores whether the narrative answers the task.",
    "Deterministic hooks — PII scan, citation check, and no-posting "
    "rule fire regardless of model output and block on failure.",
    "Human sign-off — no finding counts until an Auditor or Fraud " "Analyst confirms it.",
)


class PostgresConstitutionLookup:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active_constitution(self) -> ConstitutionPublication | None:
        """The active constitution version, newest first — or ``None``
        when no version has been promoted yet (the seed migration
        inserts version 1 as active, so this is only ``None`` before
        that migration runs)."""
        result = await self._session.execute(
            text(
                "SELECT id, version, title, content, principles, created_at "
                "FROM agent.constitution_versions "
                "WHERE status = 'active' "
                "ORDER BY version DESC LIMIT 1"
            )
        )
        row = result.first()
        if row is None:
            return None
        principles = row[4] if isinstance(row[4], list) else []
        return ConstitutionPublication(
            id=str(row[0]),
            version=row[1],
            title=row[2],
            content=row[3],
            principles=tuple(str(p) for p in principles),
            enforced_by=CONSTITUTION_ENFORCED_BY,
            published_at=row[5],
        )
