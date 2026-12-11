"""Versioned procedure packs (skills) — the prompt-registry pattern
applied to audit procedures.

Owns the ``agent.skill_packs`` lifecycle: a new version starts as a
draft, ``promote`` makes it the pack's single active version
(archiving the previously active one), and ``rollback`` is just
promoting an older version again. Reads go through
:meth:`SkillPackService.get_active`, which is also what an
investigation invokes a skill through — so a promoted procedure
reaches the next run with no code change and no redeploy.

Seeding: the store is *not* seeded on read. When no version is stored
for a name, ``get_active`` returns the seeded version-1 pack as an
in-memory version (id ``"default-<name>"``, status active) — a pure
read that never writes to the database. The stored lineage begins the
first time someone creates and promotes a version for that name; the
in-memory default can never be promoted (it has no row — ``promote``
raises ``NotFoundError`` for it, the same as for any unknown id).
"""

from __future__ import annotations

from datetime import UTC, datetime

from agent_orchestrator.domain.ports import (
    SkillInvocationRepository,
    SkillPackRepository,
)
from agent_orchestrator.domain.reasoning import (
    SkillInvocation,
    SkillPack,
    SkillStep,
)
from agent_orchestrator.domain.skills import default_skill_pack
from agent_orchestrator.shared.errors import NotFoundError, ValidationError


class SkillPackService:
    """Create/list/promote/rollback/invoke for versioned procedure packs."""

    def __init__(
        self,
        *,
        repository: SkillPackRepository | None = None,
        invocation_repository: SkillInvocationRepository | None = None,
    ) -> None:
        self._repository = repository
        self._invocations = invocation_repository

    def _require_repository(self) -> SkillPackRepository:
        if self._repository is None:
            raise ValidationError("Skill pack storage is not configured for this service instance.")
        return self._repository

    async def get_active(self, name: str) -> SkillPack | None:
        """The pack's active version — stored first, seeded fallback
        second. Returns ``None`` only when no pack ships under that
        name and none is stored."""
        if self._repository is not None:
            stored = await self._repository.get_active(name)
            if stored is not None:
                return stored
        return default_skill_pack(name)

    async def create_version(
        self,
        *,
        name: str,
        title: str,
        description: str,
        steps: list[SkillStep],
        expected_evidence: list[str],
        created_by: str | None = None,
    ) -> SkillPack:
        """Creates a new *draft* version for ``name`` — version number is
        one past the highest stored version for that name (1 when none
        exists). Creating never activates: a draft becomes live only via
        :meth:`promote`."""
        repository = self._require_repository()
        if not name.strip() or any(c.isspace() for c in name):
            raise ValidationError("Skill name must be a non-empty slug without spaces.")
        if not title.strip():
            raise ValidationError("Skill title must not be empty.")
        if not steps:
            raise ValidationError("A skill pack must contain at least one step.")
        existing = await repository.list_by_name(name)
        next_version = max((p.version for p in existing), default=0) + 1
        return await repository.create(
            SkillPack(
                id="",
                name=name,
                version=next_version,
                title=title,
                description=description,
                steps=tuple(steps),
                expected_evidence=tuple(expected_evidence),
                status="draft",
                created_by=created_by,
            )
        )

    async def list_versions(self, name: str | None) -> list[SkillPack]:
        """All stored versions, newest first — optionally narrowed to one
        name. The in-memory seeded default is not listed: it is a
        fallback, not a stored version."""
        return await self._require_repository().list_by_name(name)

    async def get_version(self, pack_id: str) -> SkillPack | None:
        return await self._require_repository().get_by_id(pack_id)

    async def promote(self, pack_id: str) -> SkillPack:
        """Makes ``pack_id`` the pack's active version and archives the
        previously active one. Promoting the already-active version is
        a no-op returning it unchanged; promoting an unknown id
        (including the ``"default-<name>"`` fallback sentinel) raises
        ``NotFoundError``."""
        repository = self._require_repository()
        pack = await repository.get_by_id(pack_id)
        if pack is None:
            raise NotFoundError(f"No skill pack {pack_id}.")
        if pack.status == "active":
            return pack
        current_active = await repository.get_active(pack.name)
        if current_active is not None and current_active.id != pack.id:
            await repository.set_status(current_active.id, status="archived")
        promoted = await repository.set_status(
            pack.id,
            status="active",
            promoted_at=datetime.now(UTC),
        )
        if promoted is None:  # pragma: no cover — get_by_id above already proved it exists
            raise NotFoundError(f"No skill pack {pack_id}.")
        return promoted

    async def rollback(self, pack_id: str) -> SkillPack:
        """Rollback is promote-by-another-name: the chosen (older)
        version becomes active and the current active one is archived."""
        return await self.promote(pack_id)

    async def invoke(
        self,
        *,
        engagement_id: str,
        run_id: str,
        skill_name: str,
    ) -> tuple[SkillPack, SkillInvocation | None]:
        """Invokes a skill for a run: resolves the active version
        (stored or seeded) and records which version ran, so the run's
        record names the exact procedure it followed. Returns
        ``(pack, invocation)`` — the invocation is ``None`` only when
        no invocation repository is wired (the pack still resolves, so
        a caller without persistence can still run the procedure)."""
        pack = await self.get_active(skill_name)
        if pack is None:
            raise NotFoundError(f"No skill pack {skill_name!r}.")
        if self._invocations is None:
            return pack, None
        invocation = await self._invocations.record(
            SkillInvocation(
                id="",
                engagement_id=engagement_id,
                run_id=run_id,
                skill_name=pack.name,
                skill_version=pack.version,
                status="invoked",
            )
        )
        return pack, invocation

    async def invocations_for_run(self, run_id: str) -> list[SkillInvocation]:
        """Every skill invocation in a run, oldest first."""
        if self._invocations is None:
            raise ValidationError(
                "Skill invocation storage is not configured for this service instance."
            )
        return await self._invocations.list_for_run(run_id)
