"""The Audit Constitution — versioned governance, enforced in the
system prompt, the judge, and human sign-off.

Owns the ``agent.constitution_versions`` lifecycle, following the
prompt-registry pattern exactly: a new version starts as a draft,
``promote`` makes it the single active version (archiving the
previously active one), and ``rollback`` is just promoting an older
version again. Reads go through :meth:`ConstitutionService.get_active`
— the text the graph nodes prepend to their system prompts, and the
text the Trust Centre publishes.

Seeding: the store is *not* seeded on read. When no version is stored,
``get_active`` returns the version-1 constitution as an in-memory
version (id ``"default-constitution"``, status active) — a pure read
that never writes to the database. The stored lineage begins the first
time someone creates and promotes a version; the in-memory default can
never be promoted (it has no row — ``promote`` raises ``NotFoundError``
for it, the same as for any unknown id).
"""

from __future__ import annotations

from datetime import UTC, datetime

from agent_orchestrator.domain.constitution import (
    CONSTITUTION_PRINCIPLES,
    CONSTITUTION_TITLE,
    CONSTITUTION_V1_TEXT,
)
from agent_orchestrator.domain.ports import ConstitutionRepository
from agent_orchestrator.domain.reasoning import ConstitutionVersion
from agent_orchestrator.shared.errors import NotFoundError, ValidationError


class ConstitutionService:
    """Create/list/promote/rollback for the Audit Constitution."""

    def __init__(self, *, repository: ConstitutionRepository | None = None) -> None:
        self._repository = repository

    def _require_repository(self) -> ConstitutionRepository:
        if self._repository is None:
            raise ValidationError(
                "Constitution storage is not configured for this service instance."
            )
        return self._repository

    async def get_active(self) -> ConstitutionVersion:
        """The active constitution — stored first, version-1 fallback
        second. Always returns a version: the fallback guarantees the
        constitution is enforced from the first run."""
        if self._repository is not None:
            stored = await self._repository.get_active()
            if stored is not None:
                return stored
        return ConstitutionVersion(
            id="default-constitution",
            version=1,
            title=CONSTITUTION_TITLE,
            content=CONSTITUTION_V1_TEXT,
            principles=CONSTITUTION_PRINCIPLES,
            status="active",
        )

    async def get_active_text(self) -> str:
        """The active constitution text — what the graph nodes prepend
        to their system prompts."""
        return (await self.get_active()).content

    async def create_version(
        self,
        *,
        title: str,
        content: str,
        principles: list[str],
        created_by: str | None = None,
    ) -> ConstitutionVersion:
        """Creates a new *draft* constitution version — version number
        is one past the highest stored version (1 when none exists).
        Creating never activates: a draft becomes live only via
        :meth:`promote`."""
        repository = self._require_repository()
        if not content.strip():
            raise ValidationError("Constitution content must not be empty.")
        if not principles:
            raise ValidationError("A constitution version must state its principles.")
        existing = await repository.list_versions()
        next_version = max((v.version for v in existing), default=0) + 1
        return await repository.create(
            ConstitutionVersion(
                id="",
                version=next_version,
                title=title.strip(),
                content=content,
                principles=tuple(principles),
                status="draft",
                created_by=created_by,
            )
        )

    async def list_versions(self) -> list[ConstitutionVersion]:
        """All stored versions, newest first. The in-memory default is
        not listed: it is a fallback, not a stored version."""
        return await self._require_repository().list_versions()

    async def get_version(self, version_id: str) -> ConstitutionVersion | None:
        return await self._require_repository().get_by_id(version_id)

    async def promote(self, version_id: str) -> ConstitutionVersion:
        """Makes ``version_id`` the active constitution and archives the
        previously active one. Promoting the already-active version is
        a no-op returning it unchanged; promoting an unknown id
        (including the ``"default-constitution"`` fallback sentinel)
        raises ``NotFoundError``."""
        repository = self._require_repository()
        version = await repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No constitution version {version_id}.")
        if version.status == "active":
            return version
        current_active = await repository.get_active()
        if current_active is not None and current_active.id != version.id:
            await repository.set_status(current_active.id, status="archived")
        promoted = await repository.set_status(
            version.id,
            status="active",
            promoted_at=datetime.now(UTC),
        )
        if promoted is None:  # pragma: no cover — get_by_id above already proved it exists
            raise NotFoundError(f"No constitution version {version_id}.")
        return promoted

    async def rollback(self, version_id: str) -> ConstitutionVersion:
        """Rollback is promote-by-another-name: the chosen (older)
        version becomes active and the current active one is archived."""
        return await self.promote(version_id)
