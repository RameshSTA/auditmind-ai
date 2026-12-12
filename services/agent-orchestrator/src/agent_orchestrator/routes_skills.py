"""Vision second read, skills, hooks and constitution routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.constitution import ConstitutionService
from agent_orchestrator.application.hooks import HookRunner
from agent_orchestrator.application.llm_usage import UsageLedger
from agent_orchestrator.application.skills_service import SkillPackService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.application.vision_service import VisionSecondReadService
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.reasoning import (
    SkillStep,
)
from agent_orchestrator.domain.skills import SEEDED_SKILL_PACKS
from agent_orchestrator.infrastructure.repositories import (
    PostgresKillSwitchRepository,
    PostgresRunRepository,
)
from agent_orchestrator.interface.dependencies import (
    get_constitution_service,
    get_current_db_user_id,
    get_hook_runner,
    get_kill_switch_repository,
    get_request_usage_ledger,
    get_run_repository,
    get_skill_pack_service,
    get_usage_service,
    get_vision_service,
    require_body_engagement_member,
    require_engagement_member,
    require_experimental_features,
    require_prompt_manager,
)
from agent_orchestrator.interface.schemas import (
    ConstitutionVersionResponse,
    CreateConstitutionRequest,
    CreateSkillPackRequest,
    HookEventResponse,
    HookResultResponse,
    HookTestRequest,
    SkillInvocationResponse,
    SkillPackResponse,
    VisionSecondReadRequest,
    VisionSecondReadResponse,
)
from agent_orchestrator.route_roles import (  # noqa: E501
    _CAN_START_RUNS,
)
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.errors import (
    KillSwitchActiveError,
    NotFoundError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_skills_routes(app: FastAPI) -> None:
    # --- Wave 8: vision second reader (Wave 7 gateway contract) ---

    @app.post("/v1/vision/second-read", tags=["vision"])
    async def vision_second_read(
        body: VisionSecondReadRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_body_engagement_member(*_CAN_START_RUNS)),
        vision_service: VisionSecondReadService = Depends(get_vision_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ) -> VisionSecondReadResponse:
        """Re-reads one low-confidence document page through a vision model —
        the endpoint the Wave 7 ingestion gateway leg POSTs to. The vision
        model transcribes what the page image shows; the ingestion service
        compares that second reading against the first reading itself.

        Config-driven, no-fake behaviour: disabled (``AGENT_VISION_ENABLED``)
        serves 503 ``vision-not-configured``; a provider with no key serves
        503 ``llm-provider-not-configured`` naming the exact env var; a
        request with no page image is rejected (a vision read without an
        image is not a vision read). The response is exactly the shape the
        Wave 7 reader expects: ``{"second_text": ..., "model_alias": ...}``.
        The alias that actually answered is reported, so a fallback serve
        (``audit-long-doc`` → ``audit-primary``) is visible, never hidden.
        The call's usage is flushed to the ledger afterwards — best-effort,
        never failing the reading itself."""
        if await kill_switch.is_active():
            raise KillSwitchActiveError(
                "The kill-switch is active: vision second readings are halted " "by an admin."
            )
        reading = await vision_service.second_read(
            engagement_id=body.engagement_id,
            document_id=body.document_id,
            page_number=body.page_number,
            first_text=body.first_text,
            page_image_base64=body.page_image_base64,
            model_alias=body.model_alias,
            residency=body.residency,
        )
        await usage_service.flush(usage_ledger, engagement_id=body.engagement_id, user_id=user_id)
        return VisionSecondReadResponse(
            second_text=reading.second_text,
            model_alias=reading.model_alias,
        )

    @app.get("/v1/skills", dependencies=[Depends(require_experimental_features)], tags=["skills"])
    async def list_skills(
        name: str | None = None,
        _user: AuthenticatedUser = Depends(get_current_user),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> list[SkillPackResponse]:
        """The skills library: stored versions, plus the seeded version-1
        pack for any name with no stored version yet. A seeded pack is a
        fallback, not a stored version — it can be replaced by creating
        and promoting a stored version, never edited in place."""
        stored = await skill_service.list_versions(name)
        names = {pack.name for pack in stored}
        seeded = [
            pack
            for pack in SEEDED_SKILL_PACKS
            if pack.name not in names and (name is None or pack.name == name)
        ]
        return [SkillPackResponse.from_entity(p) for p in stored] + [
            SkillPackResponse.from_entity(p) for p in seeded
        ]

    @app.get(
        "/v1/skills/{skill_name}",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
    )
    async def get_skill(
        skill_name: str,
        _user: AuthenticatedUser = Depends(get_current_user),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> SkillPackResponse:
        """The active version of one skill pack — stored first, seeded
        version 1 second. 404 when no pack ships under that name."""
        pack = await skill_service.get_active(skill_name)
        if pack is None:
            raise NotFoundError(f"No skill pack {skill_name!r}.")
        return SkillPackResponse.from_entity(pack)

    @app.post(
        "/v1/skills",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
        status_code=201,
    )
    async def create_skill_pack(
        body: CreateSkillPackRequest,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> SkillPackResponse:
        """Creates a new *draft* skill pack version — it becomes live
        only via promote. A governance act, gated like prompt-version
        writes (Auditor / ComplianceManager)."""
        pack = await skill_service.create_version(
            name=body.name,
            title=body.title,
            description=body.description,
            steps=[
                SkillStep(
                    title=step.title,
                    instruction=step.instruction,
                    checks=tuple(step.checks),
                )
                for step in body.steps
            ],
            expected_evidence=list(body.expected_evidence),
            created_by=user_id,
        )
        return SkillPackResponse.from_entity(pack)

    @app.post(
        "/v1/skills/{pack_id}/promote",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
    )
    async def promote_skill_pack(
        pack_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> SkillPackResponse:
        """Makes a skill pack version the pack's active one, archiving
        the previously active version."""
        return SkillPackResponse.from_entity(await skill_service.promote(pack_id))

    @app.post(
        "/v1/skills/{pack_id}/rollback",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
    )
    async def rollback_skill_pack(
        pack_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> SkillPackResponse:
        """Rollback is promote-by-another-name: the chosen (older)
        version becomes active."""
        return SkillPackResponse.from_entity(await skill_service.rollback(pack_id))

    @app.post(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/skills/{skill_name}/invoke",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
        status_code=201,
    )
    async def invoke_skill(
        engagement_id: str,
        run_id: str,
        skill_name: str,
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> dict[str, object]:
        """Invokes a skill for a run: resolves the active version and
        records which version ran, so the run's record names the exact
        procedure it followed. Returns the pack and the invocation."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        pack, invocation = await skill_service.invoke(
            engagement_id=engagement_id, run_id=run_id, skill_name=skill_name
        )
        return {
            "skill": SkillPackResponse.from_entity(pack).model_dump(),
            "invocation": (
                SkillInvocationResponse.from_entity(invocation).model_dump()
                if invocation is not None
                else None
            ),
        }

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/skills",
        dependencies=[Depends(require_experimental_features)],
        tags=["skills"],
    )
    async def list_run_skill_invocations(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        skill_service: SkillPackService = Depends(get_skill_pack_service),
    ) -> list[SkillInvocationResponse]:
        """Every skill invocation in a run, oldest first."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        return [
            SkillInvocationResponse.from_entity(i)
            for i in await skill_service.invocations_for_run(run_id)
        ]

    @app.post(
        "/v1/engagements/{engagement_id}/hooks/test",
        dependencies=[Depends(require_experimental_features)],
        tags=["hooks"],
    )
    async def test_hooks(
        engagement_id: str,
        body: HookTestRequest,
        _membership: str = Depends(require_engagement_member()),
        hook_runner: HookRunner = Depends(get_hook_runner),
    ) -> dict[str, object]:
        """Runs the deterministic hooks over a draft the way
        ``guardrail_out`` does before any write — PII scan, citation
        check, no-posting rule, constitution check — and reports each
        outcome. A failure here is what blocks the write; nothing is
        written by this call itself."""
        passages = [
            RetrievedChunk(
                chunk_id=str(item.get("chunk_id", "")),
                document_id=str(item.get("document_id", "")),
                text=str(item.get("text", "")),
                rank=float(item.get("rank", 0.0)),
            )
            for item in body.passages
        ]
        results = await hook_runner.check_pre_write(
            engagement_id=engagement_id,
            draft_text=body.draft_text,
            passages=passages,
            action_kind=body.action_kind,
            approved=body.approved,
            confidence=body.confidence,
        )
        return {
            "blocked": HookRunner.blocked(results),
            "results": [
                HookResultResponse(
                    hook=result.hook.value,
                    action=result.action,
                    passed=result.passed,
                    detail=result.detail,
                ).model_dump()
                for result in results
            ],
        }

    @app.get(
        "/v1/engagements/{engagement_id}/hooks/events",
        dependencies=[Depends(require_experimental_features)],
        tags=["hooks"],
    )
    async def list_hook_events(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        hook_runner: HookRunner = Depends(get_hook_runner),
    ) -> list[HookEventResponse]:
        """Every hook outcome for the engagement, newest first — pass or
        block, the trail shows the guardrail fired."""
        return [
            HookEventResponse.from_entity(e)
            for e in await hook_runner.events_for_engagement(engagement_id)
        ]

    @app.get("/v1/constitution", tags=["constitution"])
    async def get_constitution(
        _user: AuthenticatedUser = Depends(get_current_user),
        constitution_service: ConstitutionService = Depends(get_constitution_service),
    ) -> ConstitutionVersionResponse:
        """The active Audit Constitution — the written principles every
        investigation is held to. Always returns a version: version 1
        is the fallback until a stored version is promoted."""
        return ConstitutionVersionResponse.from_entity(await constitution_service.get_active())

    @app.get("/v1/constitution/versions", tags=["constitution"])
    async def list_constitution_versions(
        _user: AuthenticatedUser = Depends(get_current_user),
        constitution_service: ConstitutionService = Depends(get_constitution_service),
    ) -> list[ConstitutionVersionResponse]:
        """All stored constitution versions, newest first. The
        in-memory version-1 fallback is not listed: it is not a stored
        version."""
        return [
            ConstitutionVersionResponse.from_entity(v)
            for v in await constitution_service.list_versions()
        ]

    @app.post("/v1/constitution", tags=["constitution"], status_code=201)
    async def create_constitution_version(
        body: CreateConstitutionRequest,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        constitution_service: ConstitutionService = Depends(get_constitution_service),
    ) -> ConstitutionVersionResponse:
        """Creates a new *draft* constitution version — it becomes live
        only via promote. A governance act, gated like prompt-version
        writes (Auditor / ComplianceManager)."""
        version = await constitution_service.create_version(
            title=body.title,
            content=body.content,
            principles=list(body.principles),
            created_by=user_id,
        )
        return ConstitutionVersionResponse.from_entity(version)

    @app.post("/v1/constitution/{version_id}/promote", tags=["constitution"])
    async def promote_constitution_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        constitution_service: ConstitutionService = Depends(get_constitution_service),
    ) -> ConstitutionVersionResponse:
        """Makes a constitution version the active one, archiving the
        previously active version — the next run enforces the new text
        in its system prompts."""
        return ConstitutionVersionResponse.from_entity(
            await constitution_service.promote(version_id)
        )

    @app.post("/v1/constitution/{version_id}/rollback", tags=["constitution"])
    async def rollback_constitution_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        constitution_service: ConstitutionService = Depends(get_constitution_service),
    ) -> ConstitutionVersionResponse:
        """Rollback is promote-by-another-name: the chosen (older)
        version becomes active."""
        return ConstitutionVersionResponse.from_entity(
            await constitution_service.rollback(version_id)
        )
