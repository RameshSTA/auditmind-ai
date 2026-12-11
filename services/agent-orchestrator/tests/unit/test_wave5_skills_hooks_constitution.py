"""Unit tests for Wave 5 skills (versioned procedure packs), hooks
(deterministic guardrails), and the Audit Constitution.

All against in-memory fake repositories: no database, no HTTP, no
real model. Hook tests assert on behaviour (blocked / passed), not
on the underlying pattern lists.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from agent_orchestrator.application.constitution import ConstitutionService
from agent_orchestrator.application.hooks import (
    HookRunner,
    citation_hook,
    constitution_hook,
    no_posting_hook,
    pii_hook,
)
from agent_orchestrator.application.skills_service import SkillPackService
from agent_orchestrator.domain.constitution import (
    CONSTITUTION_PRINCIPLES,
    CONSTITUTION_TITLE,
)
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.reasoning import (
    ConstitutionVersion,
    HookEvent,
    HookName,
    SkillInvocation,
    SkillPack,
    SkillStep,
)
from agent_orchestrator.domain.skills import SEEDED_SKILL_PACKS, default_skill_pack
from agent_orchestrator.shared.errors import NotFoundError, ValidationError

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
RUN = "22222222-2222-2222-2222-222222222222"


# --- fakes -----------------------------------------------------------------


class FakeSkillPackRepository:
    def __init__(self) -> None:
        self._packs: dict[str, SkillPack] = {}
        self._next_id = 1

    async def create(self, pack: SkillPack) -> SkillPack:
        stored = SkillPack(
            id=f"pack-{self._next_id}",
            name=pack.name,
            version=pack.version,
            title=pack.title,
            description=pack.description,
            steps=pack.steps,
            expected_evidence=pack.expected_evidence,
            status=pack.status,
            created_by=pack.created_by,
        )
        self._next_id += 1
        self._packs[stored.id] = stored
        return stored

    async def get_by_id(self, pack_id: str) -> SkillPack | None:
        return self._packs.get(pack_id)

    async def list_by_name(self, name: str | None) -> list[SkillPack]:
        packs = [p for p in self._packs.values() if name is None or p.name == name]
        return sorted(packs, key=lambda p: p.version, reverse=True)

    async def get_active(self, name: str) -> SkillPack | None:
        actives = [p for p in self._packs.values() if p.name == name and p.status == "active"]
        return actives[0] if actives else None

    async def set_status(
        self, pack_id: str, *, status: str, promoted_at: datetime | None = None
    ) -> SkillPack | None:
        pack = self._packs.get(pack_id)
        if pack is None:
            return None
        updated = SkillPack(
            id=pack.id,
            name=pack.name,
            version=pack.version,
            title=pack.title,
            description=pack.description,
            steps=pack.steps,
            expected_evidence=pack.expected_evidence,
            status=status,
            created_by=pack.created_by,
            created_at=pack.created_at,
            promoted_at=promoted_at,
        )
        self._packs[pack_id] = updated
        return updated


class FakeSkillInvocationRepository:
    def __init__(self) -> None:
        self.invocations: list[SkillInvocation] = []

    async def record(self, invocation: SkillInvocation) -> SkillInvocation:
        stored = SkillInvocation(
            id=f"inv-{len(self.invocations) + 1}",
            engagement_id=invocation.engagement_id,
            run_id=invocation.run_id,
            skill_name=invocation.skill_name,
            skill_version=invocation.skill_version,
            status=invocation.status,
            result_summary=invocation.result_summary,
        )
        self.invocations.append(stored)
        return stored

    async def list_for_run(self, run_id: str) -> list[SkillInvocation]:
        return [i for i in self.invocations if i.run_id == run_id]


class FakeConstitutionRepository:
    def __init__(self) -> None:
        self._versions: dict[str, ConstitutionVersion] = {}
        self._next_id = 1

    async def create(self, version: ConstitutionVersion) -> ConstitutionVersion:
        stored = ConstitutionVersion(
            id=f"const-{self._next_id}",
            version=version.version,
            title=version.title,
            content=version.content,
            principles=version.principles,
            status=version.status,
            created_by=version.created_by,
        )
        self._next_id += 1
        self._versions[stored.id] = stored
        return stored

    async def get_by_id(self, version_id: str) -> ConstitutionVersion | None:
        return self._versions.get(version_id)

    async def list_versions(self) -> list[ConstitutionVersion]:
        return sorted(self._versions.values(), key=lambda v: v.version, reverse=True)

    async def get_active(self) -> ConstitutionVersion | None:
        actives = [v for v in self._versions.values() if v.status == "active"]
        return actives[0] if actives else None

    async def set_status(
        self, version_id: str, *, status: str, promoted_at: datetime | None = None
    ) -> ConstitutionVersion | None:
        version = self._versions.get(version_id)
        if version is None:
            return None
        updated = ConstitutionVersion(
            id=version.id,
            version=version.version,
            title=version.title,
            content=version.content,
            principles=version.principles,
            status=status,
            created_by=version.created_by,
            created_at=version.created_at,
            promoted_at=promoted_at,
        )
        self._versions[version_id] = updated
        return updated


class FakeHookEventRepository:
    def __init__(self) -> None:
        self.events: list[HookEvent] = []

    async def record(self, event: HookEvent) -> HookEvent:
        self.events.append(event)
        return event

    async def list_for_engagement(self, engagement_id: str) -> list[HookEvent]:
        return [e for e in self.events if e.engagement_id == engagement_id]


def _passages() -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="c1",
            document_id="d1",
            text="Invoice INV-10456 for $2,321.70 from Meridian Supplies was paid twice.",
            rank=0.01,
        )
    ]


# --- skills ----------------------------------------------------------------


def test_seeded_packs_cover_the_three_named_procedures() -> None:
    names = {pack.name for pack in SEEDED_SKILL_PACKS}
    assert names == {"journal-entry-testing", "revenue-recognition", "vendor-payments"}
    for pack in SEEDED_SKILL_PACKS:
        assert pack.steps
        assert pack.expected_evidence
        assert pack.status == "active"


async def test_skill_falls_back_to_seeded_pack_before_any_stored_version() -> None:
    service = SkillPackService()
    pack = await service.get_active("journal-entry-testing")
    assert pack is not None
    assert pack.id == "default-journal-entry-testing"
    assert pack.version == 1
    assert any("completeness" in step.title.lower() for step in pack.steps)


async def test_skill_unknown_name_returns_none() -> None:
    service = SkillPackService()
    assert await service.get_active("not-a-skill") is None
    assert default_skill_pack("not-a-skill") is None


async def test_skill_create_promote_rollback() -> None:
    repo = FakeSkillPackRepository()
    service = SkillPackService(repository=repo)
    v1 = await service.create_version(
        name="journal-entry-testing",
        title="Journal entry testing",
        description="v2 draft",
        steps=[SkillStep(title="Step one", instruction="Do step one.")],
        expected_evidence=["Ledger extract"],
    )
    assert v1.version == 1
    assert v1.status == "draft"
    promoted = await service.promote(v1.id)
    assert promoted.status == "active"
    assert (await service.get_active("journal-entry-testing")).id == v1.id
    v2 = await service.create_version(
        name="journal-entry-testing",
        title="Journal entry testing",
        description="v3 draft",
        steps=[SkillStep(title="Step one", instruction="Do step one, revised.")],
        expected_evidence=["Ledger extract"],
    )
    assert v2.version == 2
    await service.promote(v2.id)
    rolled_back = await service.rollback(v1.id)
    assert rolled_back.status == "active"
    assert rolled_back.version == 1


async def test_skill_promote_unknown_raises_not_found() -> None:
    service = SkillPackService(repository=FakeSkillPackRepository())
    with pytest.raises(NotFoundError):
        await service.promote("default-journal-entry-testing")


async def test_skill_invoke_records_the_version_used() -> None:
    repo = FakeSkillPackRepository()
    invocations = FakeSkillInvocationRepository()
    service = SkillPackService(repository=repo, invocation_repository=invocations)
    pack, invocation = await service.invoke(
        engagement_id=ENGAGEMENT, run_id=RUN, skill_name="vendor-payments"
    )
    assert pack.name == "vendor-payments"
    assert pack.version == 1
    assert invocation is not None
    assert invocation.skill_name == "vendor-payments"
    assert invocation.skill_version == 1
    assert invocation.status == "invoked"


async def test_skill_invoke_unknown_raises_not_found() -> None:
    service = SkillPackService(
        repository=FakeSkillPackRepository(),
        invocation_repository=FakeSkillInvocationRepository(),
    )
    with pytest.raises(NotFoundError):
        await service.invoke(engagement_id=ENGAGEMENT, run_id=RUN, skill_name="not-a-skill")


# --- hooks -----------------------------------------------------------------


def test_pii_hook_blocks_tfn_text_and_never_leaks_values() -> None:
    result = pii_hook("TFN 123 456 782 on the form.", action="pre_llm_use")
    assert result.passed is False
    assert result.hook == HookName.PII_SCAN
    assert "123 456 782" not in result.detail


def test_pii_hook_passes_clean_text() -> None:
    result = pii_hook("Summarize Q3 vendor spend.", action="pre_llm_use")
    assert result.passed is True


def test_citation_hook_passes_supported_draft() -> None:
    draft = "Invoice INV-10456 for $2,321.70 from Meridian Supplies was paid twice [chunk:c1]."
    result = citation_hook(draft, _passages(), action="pre_write")
    assert result.passed is True


def test_citation_hook_blocks_uncited_sentence() -> None:
    draft = "Invoice INV-10456 was paid twice. [chunk:c1] The vendor is fraudulent."
    result = citation_hook(draft, _passages(), action="pre_write")
    assert result.passed is False
    assert "no citation" in result.detail


def test_citation_hook_blocks_fabricated_citation() -> None:
    draft = "Invoice INV-10456 was paid twice. [chunk:made-up-id]"
    result = citation_hook(draft, _passages(), action="pre_write")
    assert result.passed is False


def test_no_posting_hook_blocks_unapproved_posting() -> None:
    result = no_posting_hook(action_kind="post", approved=False, action="pre_write")
    assert result.passed is False
    assert "no human approval" in result.detail


def test_no_posting_hook_allows_draft_and_approved_posting() -> None:
    assert no_posting_hook(action_kind="draft", approved=False, action="pre_write").passed is True
    assert no_posting_hook(action_kind="post", approved=True, action="pre_write").passed is True


def test_constitution_hook_blocks_low_confidence_draft() -> None:
    draft = "Invoice INV-10456 for $2,321.70 from Meridian Supplies was paid twice [chunk:c1]."
    result = constitution_hook(
        draft_text=draft, passages=_passages(), confidence=0.1, action="pre_write"
    )
    assert result.passed is False
    assert "abstention" in result.detail


async def test_hook_runner_records_every_outcome() -> None:
    repo = FakeHookEventRepository()
    runner = HookRunner(repository=repo)
    results = await runner.check_pre_write(
        engagement_id=ENGAGEMENT,
        draft_text=(
            "Invoice INV-10456 for $2,321.70 from Meridian Supplies " "was paid twice [chunk:c1]."
        ),
        passages=_passages(),
        action_kind="draft",
        confidence=0.9,
        run_id=RUN,
    )
    assert HookRunner.blocked(results) is False
    assert len(repo.events) == 4  # pii, citation, no-posting, constitution
    assert all(event.passed for event in repo.events)
    assert all(event.engagement_id == ENGAGEMENT for event in repo.events)


async def test_hook_runner_blocked_when_any_hook_fails() -> None:
    runner = HookRunner(repository=FakeHookEventRepository())
    results = await runner.check_pre_write(
        engagement_id=ENGAGEMENT,
        draft_text="TFN 123 456 782 was paid twice.",
        passages=_passages(),
        action_kind="post",
        approved=False,
        confidence=0.9,
        run_id=RUN,
    )
    assert HookRunner.blocked(results) is True
    assert any(r.hook == HookName.PII_SCAN and not r.passed for r in results)
    assert any(r.hook == HookName.NO_POSTING and not r.passed for r in results)


# --- constitution ----------------------------------------------------------


async def test_constitution_falls_back_to_version_one() -> None:
    service = ConstitutionService()
    active = await service.get_active()
    assert active.id == "default-constitution"
    assert active.version == 1
    assert active.title == CONSTITUTION_TITLE
    assert active.principles == CONSTITUTION_PRINCIPLES
    assert "Ground every claim" in active.content
    assert "Never post without approval" in active.content
    assert "Never fabricate a citation" in active.content
    assert "Abstain when unsure" in active.content
    text = await service.get_active_text()
    assert text == active.content


async def test_constitution_create_promote_rollback() -> None:
    repo = FakeConstitutionRepository()
    service = ConstitutionService(repository=repo)
    v1 = await service.create_version(
        title="Audit Constitution",
        content="Principles v2.",
        principles=["Ground every claim"],
    )
    assert v1.version == 1
    assert v1.status == "draft"
    promoted = await service.promote(v1.id)
    assert promoted.status == "active"
    assert (await service.get_active()).id == v1.id
    v2 = await service.create_version(
        title="Audit Constitution",
        content="Principles v3.",
        principles=["Ground every claim", "Abstain when unsure"],
    )
    await service.promote(v2.id)
    assert (await service.get_active()).version == 2
    rolled_back = await service.rollback(v1.id)
    assert rolled_back.version == 1
    assert (await service.get_active()).version == 1


async def test_constitution_create_rejects_empty_content_or_principles() -> None:
    service = ConstitutionService(repository=FakeConstitutionRepository())
    with pytest.raises(ValidationError):
        await service.create_version(title="x", content="  ", principles=["p"])
    with pytest.raises(ValidationError):
        await service.create_version(title="x", content="text", principles=[])
