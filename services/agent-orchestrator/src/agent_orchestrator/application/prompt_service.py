"""Prompt versioning — the versioned governance home for agent system prompts.

Owns the ``agent.prompt_versions`` lifecycle: a new version starts as a draft, ``promote``
makes it the role's single active version (archiving the previously active one), and
``rollback`` is just promoting an older version again. Reads go through
:meth:`PromptService.get_active`, which is also the :class:`PromptResolver` port the graph
nodes resolve their system prompt through — so a promoted prompt reaches the next run with no
code change and no redeploy.

Seeding: the store is *not* seeded on read. When no version is stored for a role,
``get_active`` returns the node's hardcoded prompt as an in-memory version 1 (id
``"default-<role>"``, status active) — a pure read that never writes to the database, so a
``GET`` cannot race on the partial unique index and cannot surprise an operator with a
write. The stored lineage begins the first time someone creates and promotes a version for
that role; the in-memory default can never be promoted (it has no row — ``promote`` raises
``NotFoundError`` for it, the same as for any unknown id).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from agent_orchestrator.application.nodes import default_role_prompts
from agent_orchestrator.domain.agents import AgentRole, PromptVersionStatus
from agent_orchestrator.domain.entities import PromptVersion
from agent_orchestrator.domain.ports import PromptVersionRepository
from agent_orchestrator.shared.errors import NotFoundError, ValidationError

_DEFAULT_MODEL_ALIAS = "primary-model"


class PromptService:
    """Create/list/promote/rollback for versioned role prompts; also the graph's resolver.

    ``repository`` is optional so the resolver half can run without a database (unit tests, and
    graph construction in environments without a store) — the write methods raise
    :class:`ValidationError` when no repository is configured rather than silently dropping a
    version. ``defaults`` overrides the hardcoded fallback prompts (tests inject their own);
    with none given, ``nodes.default_role_prompts()`` supplies them.
    """

    def __init__(
        self,
        *,
        repository: PromptVersionRepository | None = None,
        defaults: Mapping[AgentRole, str] | None = None,
    ) -> None:
        self._repository = repository
        self._defaults = dict(defaults) if defaults is not None else default_role_prompts()

    def _require_repository(self) -> PromptVersionRepository:
        if self._repository is None:
            raise ValidationError(
                "Prompt version storage is not configured for this service instance."
            )
        return self._repository

    async def get_active(self, role: AgentRole) -> PromptVersion | None:
        """The role's active version — stored first, hardcoded fallback second.

        Returns ``None`` only when the role has neither a stored version nor a hardcoded
        fallback (roles with no reasoning prompt of their own, e.g. Guardrail). The fallback is
        returned as an in-memory version 1 and is never persisted (see the module docstring).
        """
        if self._repository is not None:
            stored = await self._repository.get_active(role)
            if stored is not None:
                return stored
        fallback = self._defaults.get(role)
        if fallback is None:
            return None
        return PromptVersion(
            id=f"default-{role.value}",
            role=role,
            version=1,
            content=fallback,
            model_alias=_DEFAULT_MODEL_ALIAS,
            status=PromptVersionStatus.ACTIVE,
        )

    async def create_version(
        self,
        *,
        role: AgentRole,
        content: str,
        model_alias: str = _DEFAULT_MODEL_ALIAS,
        created_by: str | None = None,
    ) -> PromptVersion:
        """Creates a new *draft* version for ``role`` — version number is one past the highest
        stored version for that role (1 when none exists). Creating never activates: a draft
        becomes live only via :meth:`promote`."""
        repository = self._require_repository()
        if not content.strip():
            raise ValidationError("Prompt content must not be empty.")
        existing = await repository.list_by_role(role)
        next_version = max((v.version for v in existing), default=0) + 1
        return await repository.create(
            PromptVersion(
                id="",
                role=role,
                version=next_version,
                content=content,
                model_alias=model_alias,
                status=PromptVersionStatus.DRAFT,
                created_by=created_by,
            )
        )

    async def list_versions(self, role: AgentRole | None) -> list[PromptVersion]:
        """All stored versions, newest first — optionally narrowed to one role. The in-memory
        default is not listed: it is a fallback, not a stored version."""
        return await self._require_repository().list_by_role(role)

    async def get_version(self, version_id: str) -> PromptVersion | None:
        return await self._require_repository().get_by_id(version_id)

    async def promote(self, version_id: str) -> PromptVersion:
        """Makes ``version_id`` the role's active version and archives the previously active
        one — the one-active-version-per-role invariant, enforced here in the service (and
        backed by the migration's partial unique index). Promoting the already-active version
        is a no-op returning it unchanged; promoting an unknown id (including the
        ``"default-<role>"`` fallback sentinel) raises ``NotFoundError``."""
        repository = self._require_repository()
        version = await repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No prompt version {version_id}.")
        if version.status == PromptVersionStatus.ACTIVE:
            return version
        current_active = await repository.get_active(version.role)
        if current_active is not None and current_active.id != version.id:
            await repository.set_status(
                current_active.id, status=PromptVersionStatus.ARCHIVED
            )
        promoted = await repository.set_status(
            version.id,
            status=PromptVersionStatus.ACTIVE,
            promoted_at=datetime.now(UTC),
        )
        if promoted is None:  # pragma: no cover — get_by_id above already proved it exists
            raise NotFoundError(f"No prompt version {version_id}.")
        return promoted

    async def rollback(self, version_id: str) -> PromptVersion:
        """Rollback is promote-by-another-name: the chosen version becomes active and the
        current active one is archived. Kept as its own method (and its own route) so the
        intent is explicit in the API and the audit trail, even though the mechanics are
        identical."""
        return await self.promote(version_id)
