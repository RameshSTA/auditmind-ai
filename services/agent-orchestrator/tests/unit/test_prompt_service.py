"""Unit tests for PromptService — versioning, promotion, rollback, and the fallback default.

All against an in-memory fake repository behind the ``PromptVersionRepository`` port: no
database, no HTTP. The one-active-version-per-role invariant is asserted at the service level
(promote archives the previous active version); the migration's partial unique index is the
second enforcement of the same invariant, verified by ``make agent-migrate`` against a live
database, not here.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from agent_orchestrator.application.nodes import default_role_prompts
from agent_orchestrator.application.prompt_service import PromptService
from agent_orchestrator.domain.agents import AgentRole, PromptVersionStatus
from agent_orchestrator.domain.entities import PromptVersion
from agent_orchestrator.shared.errors import NotFoundError, ValidationError


class FakePromptVersionRepository:
    """In-memory ``PromptVersionRepository`` — the same fake-over-port discipline as
    ``tests/conftest.py``'s ``FakeLlmClient``."""

    def __init__(self) -> None:
        self._versions: dict[str, PromptVersion] = {}
        self._next_id = 1

    async def create(self, version: PromptVersion) -> PromptVersion:
        stored = PromptVersion(
            id=f"pv-{self._next_id}",
            role=version.role,
            version=version.version,
            content=version.content,
            model_alias=version.model_alias,
            status=version.status,
            created_by=version.created_by,
        )
        self._next_id += 1
        self._versions[stored.id] = stored
        return stored

    async def get_by_id(self, version_id: str) -> PromptVersion | None:
        return self._versions.get(version_id)

    async def list_by_role(self, role: AgentRole | None) -> list[PromptVersion]:
        versions = [v for v in self._versions.values() if role is None or v.role == role]
        return sorted(versions, key=lambda v: v.version, reverse=True)

    async def get_active(self, role: AgentRole) -> PromptVersion | None:
        actives = [
            v
            for v in self._versions.values()
            if v.role == role and v.status == PromptVersionStatus.ACTIVE
        ]
        return actives[0] if actives else None

    async def set_status(
        self,
        version_id: str,
        *,
        status: PromptVersionStatus,
        promoted_at: datetime | None = None,
    ) -> PromptVersion | None:
        version = self._versions.get(version_id)
        if version is None:
            return None
        updated = PromptVersion(
            id=version.id,
            role=version.role,
            version=version.version,
            content=version.content,
            model_alias=version.model_alias,
            status=status,
            created_by=version.created_by,
            created_at=version.created_at,
            promoted_at=promoted_at,
        )
        self._versions[version_id] = updated
        return updated


def _service() -> tuple[PromptService, FakePromptVersionRepository]:
    repository = FakePromptVersionRepository()
    return PromptService(repository=repository), repository


async def test_create_assigns_incrementing_versions_as_drafts() -> None:
    service, _ = _service()

    first = await service.create_version(
        role=AgentRole.PLANNER, content="planner v1", created_by="user-1"
    )
    second = await service.create_version(
        role=AgentRole.PLANNER, content="planner v2", created_by="user-1"
    )

    assert (first.version, first.status) == (1, PromptVersionStatus.DRAFT)
    assert (second.version, second.status) == (2, PromptVersionStatus.DRAFT)
    assert first.model_alias == "primary-model"
    assert first.created_by == "user-1"


async def test_create_rejects_empty_content() -> None:
    service, _ = _service()

    with pytest.raises(ValidationError):
        await service.create_version(role=AgentRole.PLANNER, content="   ")


async def test_promote_archives_the_previously_active_version() -> None:
    service, _ = _service()
    first = await service.create_version(role=AgentRole.PLANNER, content="v1")
    second = await service.create_version(role=AgentRole.PLANNER, content="v2")

    await service.promote(first.id)
    promoted = await service.promote(second.id)

    assert promoted.status == PromptVersionStatus.ACTIVE
    assert promoted.promoted_at is not None
    assert (await service.get_version(first.id)).status == PromptVersionStatus.ARCHIVED
    actives = [
        v
        for v in await service.list_versions(AgentRole.PLANNER)
        if v.status == PromptVersionStatus.ACTIVE
    ]
    assert [v.id for v in actives] == [second.id]


async def test_promote_is_idempotent_for_the_already_active_version() -> None:
    service, _ = _service()
    first = await service.create_version(role=AgentRole.PLANNER, content="v1")

    once = await service.promote(first.id)
    twice = await service.promote(first.id)

    assert once.id == twice.id == first.id
    assert twice.status == PromptVersionStatus.ACTIVE


async def test_promote_of_an_unknown_id_raises_not_found() -> None:
    service, _ = _service()

    with pytest.raises(NotFoundError):
        await service.promote("pv-does-not-exist")


async def test_rollback_restores_the_older_version() -> None:
    service, _ = _service()
    first = await service.create_version(role=AgentRole.PLANNER, content="v1")
    second = await service.create_version(role=AgentRole.PLANNER, content="v2")
    await service.promote(first.id)
    await service.promote(second.id)

    rolled_back = await service.rollback(first.id)

    assert rolled_back.id == first.id
    assert rolled_back.status == PromptVersionStatus.ACTIVE
    assert (await service.get_version(second.id)).status == PromptVersionStatus.ARCHIVED
    assert (await service.get_active(AgentRole.PLANNER)).id == first.id


async def test_get_active_falls_back_to_the_hardcoded_default() -> None:
    service, _ = _service()

    active = await service.get_active(AgentRole.PLANNER)

    assert active is not None
    assert active.id == "default-planner"
    assert active.version == 1
    assert active.status == PromptVersionStatus.ACTIVE
    assert active.content == default_role_prompts()[AgentRole.PLANNER]


async def test_get_active_returns_the_stored_version_when_one_exists() -> None:
    service, _ = _service()
    stored = await service.create_version(role=AgentRole.RETRIEVAL, content="custom retrieval")
    await service.promote(stored.id)

    active = await service.get_active(AgentRole.RETRIEVAL)

    assert active is not None
    assert active.id == stored.id
    assert active.content == "custom retrieval"


async def test_get_active_returns_none_for_a_role_with_no_prompt() -> None:
    service, _ = _service()

    assert await service.get_active(AgentRole.GUARDRAIL) is None


async def test_get_active_fallback_cannot_be_promoted() -> None:
    service, _ = _service()

    with pytest.raises(NotFoundError):
        await service.promote("default-planner")


async def test_list_versions_filters_by_role() -> None:
    service, _ = _service()
    await service.create_version(role=AgentRole.PLANNER, content="p1")
    await service.create_version(role=AgentRole.RETRIEVAL, content="r1")
    await service.create_version(role=AgentRole.PLANNER, content="p2")

    planner_versions = await service.list_versions(AgentRole.PLANNER)
    all_versions = await service.list_versions(None)

    assert [v.version for v in planner_versions] == [2, 1]
    assert len(all_versions) == 3


async def test_writes_without_a_repository_raise_validation_error() -> None:
    service = PromptService(repository=None)

    with pytest.raises(ValidationError):
        await service.create_version(role=AgentRole.PLANNER, content="v1")
    with pytest.raises(ValidationError):
        await service.list_versions(None)


async def test_resolver_without_a_repository_still_falls_back_to_defaults() -> None:
    service = PromptService(repository=None)

    active = await service.get_active(AgentRole.EVALUATION)

    assert active is not None
    assert active.content == default_role_prompts()[AgentRole.EVALUATION]
