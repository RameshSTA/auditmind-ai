"""Postgres adapters for the ``RunRepository`` and ``HitlRepository`` ports.

Both write through SQLAlchemy the same way ``apps/api``'s owned-table repositories do — the
``agent`` schema is this service's, so it owns its writes. Every method operates within the
request's own RLS-bound session (``app.current_user_id`` set by ``set_rls_user_context``), so none
of these queries adds a ``WHERE engagement_id`` clause of its own for isolation: the RLS policy on
each ``agent.*`` table enforces it, exactly as it does for every engagement-scoped table in
``apps/api``. A row a caller has no membership for is invisible — a get returns ``None`` and a
list omits it, the database's doing, not a filter here.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from agent_orchestrator.domain.agents import (
    AgentRole,
    HitlDecision,
    MessageRole,
    MessageType,
    PromptVersionStatus,
    RunStatus,
)
from agent_orchestrator.domain.entities import (
    AgentRun,
    AiConfig,
    EvalRun,
    HitlInterrupt,
    KillSwitchEvent,
    LlmModelVersion,
    Message,
    PromptVersion,
    RunStep,
)
from agent_orchestrator.domain.reasoning import (
    CompactionEvent,
    ConstitutionVersion,
    HookEvent,
    HookName,
    ReasoningTrace,
    RuledOut,
    SkillInvocation,
    SkillPack,
    SkillStep,
    SubagentActivity,
    SubagentRole,
    SubagentVerdict,
    ThinkingEffort,
)
from agent_orchestrator.infrastructure.models import (
    AgentRunModel,
    AiConfigModel,
    CompactionEventModel,
    ConstitutionVersionModel,
    EvalRunModel,
    HitlInterruptModel,
    HookEventModel,
    KillSwitchEventModel,
    LlmModelVersionModel,
    MessageModel,
    PromptVersionModel,
    ReasoningTraceModel,
    RunStepModel,
    SkillInvocationModel,
    SkillPackModel,
    SubagentActivityModel,
)


def _run_to_entity(model: AgentRunModel) -> AgentRun:
    return AgentRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        use_case=model.use_case,
        status=RunStatus(model.status),
        initiated_by=str(model.initiated_by),
        task=model.task,
        created_at=model.created_at,
    )


def _interrupt_to_entity(model: HitlInterruptModel) -> HitlInterrupt:
    return HitlInterrupt(
        id=str(model.id),
        run_id=str(model.run_id),
        engagement_id=str(model.engagement_id),
        step_name=model.step_name,
        decision=HitlDecision(model.decision) if model.decision is not None else None,
        reviewer_id=str(model.reviewer_id) if model.reviewer_id is not None else None,
        reason=model.reason,
        created_at=model.created_at,
        resolved_at=model.resolved_at,
    )


class PostgresRunRepository:
    """``RunRepository`` backed by ``agent.runs``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_run(self, run: AgentRun) -> AgentRun:
        model = AgentRunModel(
            engagement_id=run.engagement_id,
            use_case=run.use_case,
            status=run.status.value,
            initiated_by=run.initiated_by,
            task=run.task,
        )
        self._session.add(model)
        await self._session.flush()
        return _run_to_entity(model)

    async def get_run(self, run_id: str) -> AgentRun | None:
        result = await self._session.execute(
            select(AgentRunModel).where(AgentRunModel.id == run_id)
        )
        model = result.scalar_one_or_none()
        return _run_to_entity(model) if model is not None else None

    async def set_status(self, run_id: str, status: RunStatus) -> None:
        result = await self._session.execute(
            select(AgentRunModel).where(AgentRunModel.id == run_id)
        )
        model = result.scalar_one_or_none()
        # A None here means RLS hid the row (or it never existed) — silently do nothing rather than
        # raise, matching the "the database decides visibility" contract the get above documents.
        if model is not None:
            model.status = status.value

    async def transition_status(
        self,
        run_id: str,
        *,
        from_statuses: tuple[RunStatus, ...],
        to_status: RunStatus,
    ) -> bool:
        # One UPDATE whose WHERE carries the expected current status: the
        # database, not the caller, decides the winner when a kill and a
        # normal finish race. A rowcount of 0 means the run was already in
        # another status (or RLS hid it) — the caller re-reads to find out
        # which, rather than this method guessing.
        result = await self._session.execute(
            update(AgentRunModel)
            .where(AgentRunModel.id == run_id)
            .where(AgentRunModel.status.in_([s.value for s in from_statuses]))
            .values(status=to_status.value)
        )
        # ``execute`` types an UPDATE result as ``Result`` (no ``rowcount``
        # attribute); the cast is the same precedent
        # ``retrieval/infrastructure/embedding_index.py`` uses.
        return cast(CursorResult[Any], result).rowcount > 0

    async def list_runs(self, engagement_id: str) -> list[AgentRun]:
        # No WHERE engagement_id here on purpose — RLS scopes the result to the caller's engagements
        # already. The argument is retained in the port for callers that key their own logic on it.
        result = await self._session.execute(
            select(AgentRunModel)
            .where(AgentRunModel.engagement_id == engagement_id)
            .order_by(AgentRunModel.created_at.desc())
        )
        return [_run_to_entity(m) for m in result.scalars().all()]


class PostgresHitlRepository:
    """``HitlRepository`` backed by ``agent.hitl_interrupts``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def open_interrupt(self, interrupt: HitlInterrupt) -> HitlInterrupt:
        model = HitlInterruptModel(
            run_id=interrupt.run_id,
            engagement_id=interrupt.engagement_id,
            step_name=interrupt.step_name,
        )
        self._session.add(model)
        await self._session.flush()
        return _interrupt_to_entity(model)

    async def get_interrupt(self, interrupt_id: str) -> HitlInterrupt | None:
        result = await self._session.execute(
            select(HitlInterruptModel).where(HitlInterruptModel.id == interrupt_id)
        )
        model = result.scalar_one_or_none()
        return _interrupt_to_entity(model) if model is not None else None

    async def resolve(
        self, interrupt_id: str, *, decision: HitlDecision, reviewer_id: str, reason: str | None
    ) -> HitlInterrupt:
        result = await self._session.execute(
            select(HitlInterruptModel).where(HitlInterruptModel.id == interrupt_id)
        )
        model = result.scalar_one()
        model.decision = decision.value
        model.reviewer_id = reviewer_id  # type: ignore[assignment]
        model.reason = reason
        model.resolved_at = datetime.now(UTC)
        return _interrupt_to_entity(model)

    async def list_open_for_run(self, run_id: str) -> list[HitlInterrupt]:
        result = await self._session.execute(
            select(HitlInterruptModel)
            .where(HitlInterruptModel.run_id == run_id)
            .where(HitlInterruptModel.decision.is_(None))
            .order_by(HitlInterruptModel.created_at.asc())
        )
        return [_interrupt_to_entity(m) for m in result.scalars().all()]

    async def list_all_for_engagement(self, engagement_id: str) -> list[HitlInterrupt]:
        result = await self._session.execute(
            select(HitlInterruptModel)
            .where(HitlInterruptModel.engagement_id == engagement_id)
            .order_by(HitlInterruptModel.created_at.desc())
        )
        return [_interrupt_to_entity(m) for m in result.scalars().all()]


def _message_to_entity(model: MessageModel) -> Message:
    return Message(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        user_id=str(model.user_id),
        role=MessageRole(model.role),
        message_type=MessageType(model.message_type),
        content=model.content,
        run_id=str(model.run_id) if model.run_id is not None else None,
        metadata=model.extra,
        created_at=model.created_at,
    )


class PostgresMessageRepository:
    """``MessageRepository`` backed by ``agent.messages``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_message(self, message: Message) -> Message:
        model = MessageModel(
            engagement_id=message.engagement_id,
            user_id=message.user_id,
            role=message.role.value,
            message_type=message.message_type.value,
            content=message.content,
            run_id=message.run_id,
            extra=message.metadata,
        )
        self._session.add(model)
        await self._session.flush()
        return _message_to_entity(model)

    async def get_message(self, message_id: str) -> Message | None:
        result = await self._session.execute(
            select(MessageModel).where(MessageModel.id == message_id)
        )
        model = result.scalar_one_or_none()
        return _message_to_entity(model) if model is not None else None

    async def list_messages(self, *, engagement_id: str, user_id: str) -> list[Message]:
        # No WHERE engagement_id/user_id filtering for isolation beyond what RLS already enforces
        # (a private-thread policy checking BOTH membership and user_id — see the migration) —
        # these arguments narrow an already-correctly-scoped result, matching every other
        # repository's stated convention in this service.
        result = await self._session.execute(
            select(MessageModel)
            .where(MessageModel.engagement_id == engagement_id)
            .where(MessageModel.user_id == user_id)
            .order_by(MessageModel.created_at.asc())
        )
        return [_message_to_entity(m) for m in result.scalars().all()]


def _prompt_version_to_entity(model: PromptVersionModel) -> PromptVersion:
    return PromptVersion(
        id=str(model.id),
        role=AgentRole(model.role),
        version=model.version,
        content=model.content,
        model_alias=model.model_alias,
        status=PromptVersionStatus(model.status),
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        promoted_at=model.promoted_at,
    )


class PostgresPromptVersionRepository:
    """``PromptVersionRepository`` backed by ``agent.prompt_versions``.

    Global-by-role, so no engagement scoping applies here — the table's RLS policy is
    deliberately permissive (``USING (true)``; see the migration) and the API layer gates
    writes to Auditor/ComplianceManager JWT roles.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, version: PromptVersion) -> PromptVersion:
        model = PromptVersionModel(
            role=version.role.value,
            version=version.version,
            content=version.content,
            model_alias=version.model_alias,
            status=version.status.value,
            created_by=uuid.UUID(version.created_by) if version.created_by is not None else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _prompt_version_to_entity(model)

    async def get_by_id(self, version_id: str) -> PromptVersion | None:
        result = await self._session.execute(
            select(PromptVersionModel).where(PromptVersionModel.id == version_id)
        )
        model = result.scalar_one_or_none()
        return _prompt_version_to_entity(model) if model is not None else None

    async def list_by_role(self, role: AgentRole | None) -> list[PromptVersion]:
        query = select(PromptVersionModel)
        if role is not None:
            query = query.where(PromptVersionModel.role == role.value)
        result = await self._session.execute(
            query.order_by(
                PromptVersionModel.role.asc(),
                PromptVersionModel.version.desc(),
            )
        )
        return [_prompt_version_to_entity(m) for m in result.scalars().all()]

    async def get_active(self, role: AgentRole) -> PromptVersion | None:
        result = await self._session.execute(
            select(PromptVersionModel)
            .where(PromptVersionModel.role == role.value)
            .where(PromptVersionModel.status == PromptVersionStatus.ACTIVE.value)
        )
        model = result.scalar_one_or_none()
        return _prompt_version_to_entity(model) if model is not None else None

    async def set_status(
        self,
        version_id: str,
        *,
        status: PromptVersionStatus,
        promoted_at: datetime | None = None,
    ) -> PromptVersion | None:
        result = await self._session.execute(
            select(PromptVersionModel).where(PromptVersionModel.id == version_id)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        model.status = status.value
        model.promoted_at = promoted_at
        await self._session.flush()
        return _prompt_version_to_entity(model)


def _eval_run_to_entity(model: EvalRunModel) -> EvalRun:
    return EvalRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        status=model.status,
        case_count=model.case_count,
        pass_count=model.pass_count,
        aggregate=model.aggregate,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        model_alias=model.model_alias,
    )


class PostgresEvalRunRepository:
    """``EvalRunRepository`` backed by ``agent.eval_runs`` — append-only, like
    ``agent.messages``: a run is created complete and never updated."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, run: EvalRun) -> EvalRun:
        model = EvalRunModel(
            engagement_id=run.engagement_id,
            status=run.status,
            case_count=run.case_count,
            pass_count=run.pass_count,
            aggregate=run.aggregate,
            created_by=uuid.UUID(run.created_by) if run.created_by is not None else None,
            model_alias=run.model_alias,
        )
        self._session.add(model)
        await self._session.flush()
        return _eval_run_to_entity(model)

    async def get_by_id(self, run_id: str) -> EvalRun | None:
        result = await self._session.execute(select(EvalRunModel).where(EvalRunModel.id == run_id))
        model = result.scalar_one_or_none()
        return _eval_run_to_entity(model) if model is not None else None

    async def list_for_engagement(self, engagement_id: str) -> list[EvalRun]:
        # The WHERE narrows an already-RLS-scoped result, matching every other repository's
        # stated convention in this service.
        result = await self._session.execute(
            select(EvalRunModel)
            .where(EvalRunModel.engagement_id == engagement_id)
            .order_by(EvalRunModel.created_at.desc())
        )
        return [_eval_run_to_entity(m) for m in result.scalars().all()]


def _to_run_step_entity(model: RunStepModel) -> RunStep:
    return RunStep(
        id=str(model.id),
        run_id=str(model.run_id),
        engagement_id=str(model.engagement_id),
        sequence=model.sequence,
        node_name=model.node_name,
        status=model.status,
        started_at=model.started_at,
        finished_at=model.finished_at,
        duration_ms=model.duration_ms,
        output_keys=list(model.output_keys or []),
        error=model.error,
    )


class PostgresStepRepository:
    """``StepRepository`` backed by ``agent.run_steps``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_step(self, step: RunStep) -> RunStep:
        model = RunStepModel(
            id=uuid.UUID(step.id) if step.id else uuid.uuid4(),
            run_id=uuid.UUID(step.run_id),
            engagement_id=uuid.UUID(step.engagement_id),
            sequence=step.sequence,
            node_name=step.node_name,
            status=step.status,
            started_at=step.started_at,
            finished_at=step.finished_at,
            duration_ms=step.duration_ms,
            output_keys=step.output_keys,
            error=step.error,
        )
        self._session.add(model)
        await self._session.flush()
        return _to_run_step_entity(model)

    async def list_steps(self, run_id: str) -> list[RunStep]:
        result = await self._session.execute(
            select(RunStepModel)
            .where(RunStepModel.run_id == uuid.UUID(run_id))
            .order_by(RunStepModel.sequence.asc(), RunStepModel.id.asc())
        )
        return [_to_run_step_entity(m) for m in result.scalars().all()]


def _to_kill_switch_entity(model: KillSwitchEventModel) -> KillSwitchEvent:
    return KillSwitchEvent(
        id=str(model.id),
        active=model.active,
        actor_id=str(model.actor_id),
        reason=model.reason,
        created_at=model.created_at,
    )


class PostgresKillSwitchRepository:
    """``KillSwitchRepository`` backed by ``agent.kill_switch_events``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def is_active(self) -> bool:
        latest = await self.latest_event()
        return latest.active if latest is not None else False

    async def record_event(self, *, active: bool, actor_id: str, reason: str) -> KillSwitchEvent:
        model = KillSwitchEventModel(
            active=active,
            actor_id=uuid.UUID(actor_id),
            reason=reason,
        )
        self._session.add(model)
        await self._session.flush()
        return _to_kill_switch_entity(model)

    async def latest_event(self) -> KillSwitchEvent | None:
        result = await self._session.execute(
            select(KillSwitchEventModel).order_by(
                KillSwitchEventModel.created_at.desc(), KillSwitchEventModel.id.desc()
            )
        )
        model = result.scalars().first()
        return _to_kill_switch_entity(model) if model is not None else None


def _ai_config_to_entity(model: AiConfigModel) -> AiConfig:
    return AiConfig(
        engagement_id=str(model.engagement_id),
        model_primary=model.model_primary,
        model_fast=model.model_fast,
        top_k=model.top_k,
        guardrail_strictness=model.guardrail_strictness,
        temperature=model.temperature,
        daily_budget_usd=model.daily_budget_usd,
        eval_pending=model.eval_pending,
        last_eval_run_id=(
            str(model.last_eval_run_id) if model.last_eval_run_id is not None else None
        ),
        model_rag=model.model_rag,
        model_orchestration=model.model_orchestration,
        model_classification=model.model_classification,
        model_adjudication=model.model_adjudication,
        model_report=model.model_report,
        data_residency=model.data_residency,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _llm_model_version_to_entity(model: LlmModelVersionModel) -> LlmModelVersion:
    return LlmModelVersion(
        id=str(model.id),
        alias=model.alias,
        vendor_model_id=model.vendor_model_id,
        provider=model.provider,
        status=model.status,
        alias_role=model.alias_role,
        traffic_share=model.traffic_share,
        prompt_version_id=(
            str(model.prompt_version_id) if model.prompt_version_id is not None else None
        ),
        eval_scores=dict(model.eval_scores) if model.eval_scores else None,
        eval_run_id=str(model.eval_run_id) if model.eval_run_id is not None else None,
        approver=str(model.approver) if model.approver is not None else None,
        deployed_at=model.deployed_at,
        rollback_target_id=(
            str(model.rollback_target_id) if model.rollback_target_id is not None else None
        ),
        residency=model.residency,
        index_pricing=dict(model.index_pricing) if model.index_pricing else None,
        pricing_source=model.pricing_source,
        notes=model.notes,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _llm_model_version_to_model(version: LlmModelVersion) -> LlmModelVersionModel:
    return LlmModelVersionModel(
        id=uuid.UUID(version.id) if version.id else uuid.uuid4(),
        alias=version.alias,
        vendor_model_id=version.vendor_model_id,
        provider=version.provider,
        status=version.status,
        alias_role=version.alias_role,
        traffic_share=version.traffic_share,
        prompt_version_id=(
            uuid.UUID(version.prompt_version_id) if version.prompt_version_id is not None else None
        ),
        eval_scores=version.eval_scores or {},
        eval_run_id=(uuid.UUID(version.eval_run_id) if version.eval_run_id is not None else None),
        approver=(uuid.UUID(version.approver) if version.approver is not None else None),
        deployed_at=version.deployed_at,
        rollback_target_id=(
            uuid.UUID(version.rollback_target_id)
            if version.rollback_target_id is not None
            else None
        ),
        residency=version.residency,
        index_pricing=version.index_pricing,
        pricing_source=version.pricing_source,
        notes=version.notes,
        created_by=(uuid.UUID(version.created_by) if version.created_by is not None else None),
    )


class PostgresLlmModelRegistryRepository:
    """``LlmModelRegistryRepository`` backed by ``agent.llm_model_versions`` — global rows,
    upserted by id (``session.merge``)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, version: LlmModelVersion) -> LlmModelVersion:
        model = _llm_model_version_to_model(version)
        self._session.add(model)
        await self._session.flush()
        return _llm_model_version_to_entity(model)

    async def get_by_id(self, version_id: str) -> LlmModelVersion | None:
        result = await self._session.execute(
            select(LlmModelVersionModel).where(LlmModelVersionModel.id == version_id)
        )
        model = result.scalar_one_or_none()
        return _llm_model_version_to_entity(model) if model is not None else None

    async def list_versions(
        self, *, alias: str | None = None, status: str | None = None
    ) -> list[LlmModelVersion]:
        stmt = select(LlmModelVersionModel).order_by(
            LlmModelVersionModel.created_at.desc(), LlmModelVersionModel.id.desc()
        )
        if alias is not None:
            stmt = stmt.where(LlmModelVersionModel.alias == alias)
        if status is not None:
            stmt = stmt.where(LlmModelVersionModel.status == status)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_llm_model_version_to_entity(row) for row in rows]

    async def get_champion(self, alias: str) -> LlmModelVersion | None:
        result = await self._session.execute(
            select(LlmModelVersionModel).where(
                LlmModelVersionModel.alias == alias,
                LlmModelVersionModel.alias_role == "champion",
                LlmModelVersionModel.status == "prod",
            )
        )
        model = result.scalar_one_or_none()
        return _llm_model_version_to_entity(model) if model is not None else None

    async def update(self, version: LlmModelVersion) -> LlmModelVersion:
        merged = await self._session.merge(_llm_model_version_to_model(version))
        await self._session.flush()
        return _llm_model_version_to_entity(merged)


class PostgresAiConfigRepository:
    """``AiConfigRepository`` backed by ``agent.ai_configs`` — one row per
    engagement, upserted (``session.merge`` on the engagement PK)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_engagement(self, engagement_id: str) -> AiConfig | None:
        result = await self._session.execute(
            select(AiConfigModel).where(AiConfigModel.engagement_id == engagement_id)
        )
        model = result.scalar_one_or_none()
        return _ai_config_to_entity(model) if model is not None else None

    async def upsert(self, config: AiConfig) -> AiConfig:
        model = AiConfigModel(
            engagement_id=uuid.UUID(config.engagement_id),
            model_primary=config.model_primary,
            model_fast=config.model_fast,
            top_k=config.top_k,
            guardrail_strictness=config.guardrail_strictness,
            temperature=config.temperature,
            daily_budget_usd=config.daily_budget_usd,
            eval_pending=config.eval_pending,
            model_rag=config.model_rag,
            model_orchestration=config.model_orchestration,
            model_classification=config.model_classification,
            model_adjudication=config.model_adjudication,
            model_report=config.model_report,
            data_residency=config.data_residency,
            last_eval_run_id=(
                uuid.UUID(config.last_eval_run_id) if config.last_eval_run_id is not None else None
            ),
        )
        merged = await self._session.merge(model)
        await self._session.flush()
        return _ai_config_to_entity(merged)


def _reasoning_trace_to_entity(model: ReasoningTraceModel) -> ReasoningTrace:
    return ReasoningTrace(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        step_name=model.step_name,
        effort=ThinkingEffort(model.effort),
        model_alias=model.model_alias,
        considered=tuple(model.considered or []),
        ruled_out=tuple(
            RuledOut(claim=str(item.get("claim", "")), reason=str(item.get("reason", "")))
            for item in (model.ruled_out or [])
            if isinstance(item, dict)
        ),
        confidence=model.confidence,
        what_would_change=model.what_would_change,
        summary=model.summary,
        run_id=str(model.run_id) if model.run_id is not None else None,
        finding_id=str(model.finding_id) if model.finding_id is not None else None,
        thinking_tokens=model.thinking_tokens,
        abstained=model.abstained,
        created_at=model.created_at,
    )


def _subagent_activity_to_entity(model: SubagentActivityModel) -> SubagentActivity:
    return SubagentActivity(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        role=SubagentRole(model.role),
        model_alias=model.model_alias,
        task=model.task,
        summary=model.summary,
        verdict=SubagentVerdict(model.verdict),
        run_id=str(model.run_id) if model.run_id is not None else None,
        finding_id=str(model.finding_id) if model.finding_id is not None else None,
        confidence=model.confidence,
        challenge_notes=model.challenge_notes,
        created_at=model.created_at,
    )


def _compaction_event_to_entity(model: CompactionEventModel) -> CompactionEvent:
    return CompactionEvent(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        run_id=str(model.run_id),
        steps_compacted=model.steps_compacted,
        tokens_before=model.tokens_before,
        tokens_after=model.tokens_after,
        summary=model.summary,
        created_at=model.created_at,
    )


def _skill_pack_to_entity(model: SkillPackModel) -> SkillPack:
    steps: list[SkillStep] = []
    for item in model.steps or []:
        if isinstance(item, dict):
            steps.append(
                SkillStep(
                    title=str(item.get("title", "")),
                    instruction=str(item.get("instruction", "")),
                    checks=tuple(str(c) for c in item.get("checks", []) or []),
                )
            )
    return SkillPack(
        id=str(model.id),
        name=model.name,
        version=model.version,
        title=model.title,
        description=model.description,
        steps=tuple(steps),
        expected_evidence=tuple(model.expected_evidence or []),
        status=model.status,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        promoted_at=model.promoted_at,
    )


def _skill_invocation_to_entity(model: SkillInvocationModel) -> SkillInvocation:
    return SkillInvocation(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        run_id=str(model.run_id),
        skill_name=model.skill_name,
        skill_version=model.skill_version,
        status=model.status,
        result_summary=model.result_summary,
        created_at=model.created_at,
    )


def _hook_event_to_entity(model: HookEventModel) -> HookEvent:
    return HookEvent(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        hook=HookName(model.hook),
        action=model.action,
        passed=model.passed,
        detail=model.detail,
        run_id=str(model.run_id) if model.run_id is not None else None,
        created_at=model.created_at,
    )


def _constitution_to_entity(model: ConstitutionVersionModel) -> ConstitutionVersion:
    return ConstitutionVersion(
        id=str(model.id),
        version=model.version,
        title=model.title,
        content=model.content,
        principles=tuple(model.principles or []),
        status=model.status,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        promoted_at=model.promoted_at,
    )


class PostgresReasoningTraceRepository:
    """``ReasoningTraceRepository`` backed by ``agent.reasoning_traces``.

    Append-only: traces are recorded, never updated — there is no
    ``set_status`` here, the same discipline ``agent.eval_runs`` follows.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, trace: ReasoningTrace) -> ReasoningTrace:
        model = ReasoningTraceModel(
            engagement_id=uuid.UUID(trace.engagement_id),
            run_id=uuid.UUID(trace.run_id) if trace.run_id is not None else None,
            finding_id=(uuid.UUID(trace.finding_id) if trace.finding_id is not None else None),
            step_name=trace.step_name,
            effort=trace.effort.value,
            model_alias=trace.model_alias,
            considered=list(trace.considered),
            ruled_out=[{"claim": item.claim, "reason": item.reason} for item in trace.ruled_out],
            confidence=trace.confidence,
            what_would_change=trace.what_would_change,
            summary=trace.summary,
            thinking_tokens=trace.thinking_tokens,
            abstained=trace.abstained,
        )
        self._session.add(model)
        await self._session.flush()
        return _reasoning_trace_to_entity(model)

    async def get_by_id(self, trace_id: str) -> ReasoningTrace | None:
        result = await self._session.execute(
            select(ReasoningTraceModel).where(ReasoningTraceModel.id == trace_id)
        )
        model = result.scalar_one_or_none()
        return _reasoning_trace_to_entity(model) if model is not None else None

    async def list_for_finding(self, finding_id: str) -> list[ReasoningTrace]:
        result = await self._session.execute(
            select(ReasoningTraceModel)
            .where(ReasoningTraceModel.finding_id == finding_id)
            .order_by(ReasoningTraceModel.created_at.asc())
        )
        return [_reasoning_trace_to_entity(m) for m in result.scalars().all()]

    async def list_for_run(self, run_id: str) -> list[ReasoningTrace]:
        result = await self._session.execute(
            select(ReasoningTraceModel)
            .where(ReasoningTraceModel.run_id == run_id)
            .order_by(ReasoningTraceModel.created_at.asc())
        )
        return [_reasoning_trace_to_entity(m) for m in result.scalars().all()]

    async def total_thinking_tokens_for_run(self, run_id: str) -> int:
        result = await self._session.execute(
            select(func.coalesce(func.sum(ReasoningTraceModel.thinking_tokens), 0)).where(
                ReasoningTraceModel.run_id == run_id
            )
        )
        return int(result.scalar_one())


class PostgresSubagentActivityRepository:
    """``SubagentActivityRepository`` backed by ``agent.subagent_activities``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, activity: SubagentActivity) -> SubagentActivity:
        model = SubagentActivityModel(
            engagement_id=uuid.UUID(activity.engagement_id),
            run_id=uuid.UUID(activity.run_id) if activity.run_id is not None else None,
            finding_id=(
                uuid.UUID(activity.finding_id) if activity.finding_id is not None else None
            ),
            role=activity.role.value,
            model_alias=activity.model_alias,
            task=activity.task,
            summary=activity.summary,
            verdict=activity.verdict.value,
            confidence=activity.confidence,
            challenge_notes=activity.challenge_notes,
        )
        self._session.add(model)
        await self._session.flush()
        return _subagent_activity_to_entity(model)

    async def list_for_run(self, run_id: str) -> list[SubagentActivity]:
        result = await self._session.execute(
            select(SubagentActivityModel)
            .where(SubagentActivityModel.run_id == run_id)
            .order_by(SubagentActivityModel.created_at.asc())
        )
        return [_subagent_activity_to_entity(m) for m in result.scalars().all()]

    async def list_for_engagement(self, engagement_id: str) -> list[SubagentActivity]:
        result = await self._session.execute(
            select(SubagentActivityModel)
            .where(SubagentActivityModel.engagement_id == engagement_id)
            .order_by(SubagentActivityModel.created_at.desc())
        )
        return [_subagent_activity_to_entity(m) for m in result.scalars().all()]


class PostgresCompactionEventRepository:
    """``CompactionEventRepository`` backed by ``agent.compaction_events``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, event: CompactionEvent) -> CompactionEvent:
        model = CompactionEventModel(
            engagement_id=uuid.UUID(event.engagement_id),
            run_id=uuid.UUID(event.run_id),
            steps_compacted=event.steps_compacted,
            tokens_before=event.tokens_before,
            tokens_after=event.tokens_after,
            summary=event.summary,
        )
        self._session.add(model)
        await self._session.flush()
        return _compaction_event_to_entity(model)

    async def list_for_run(self, run_id: str) -> list[CompactionEvent]:
        result = await self._session.execute(
            select(CompactionEventModel)
            .where(CompactionEventModel.run_id == run_id)
            .order_by(CompactionEventModel.created_at.asc())
        )
        return [_compaction_event_to_entity(m) for m in result.scalars().all()]


class PostgresSkillPackRepository:
    """``SkillPackRepository`` backed by ``agent.skill_packs`` — the
    prompt-registry lifecycle (draft → promote → active, one active
    version per name). Global-by-name, like prompt versions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, pack: SkillPack) -> SkillPack:
        model = SkillPackModel(
            name=pack.name,
            version=pack.version,
            title=pack.title,
            description=pack.description,
            steps=[
                {
                    "title": step.title,
                    "instruction": step.instruction,
                    "checks": list(step.checks),
                }
                for step in pack.steps
            ],
            expected_evidence=list(pack.expected_evidence),
            status=pack.status,
            created_by=uuid.UUID(pack.created_by) if pack.created_by is not None else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _skill_pack_to_entity(model)

    async def get_by_id(self, pack_id: str) -> SkillPack | None:
        result = await self._session.execute(
            select(SkillPackModel).where(SkillPackModel.id == pack_id)
        )
        model = result.scalar_one_or_none()
        return _skill_pack_to_entity(model) if model is not None else None

    async def list_by_name(self, name: str | None) -> list[SkillPack]:
        query = select(SkillPackModel)
        if name is not None:
            query = query.where(SkillPackModel.name == name)
        result = await self._session.execute(
            query.order_by(SkillPackModel.name.asc(), SkillPackModel.version.desc())
        )
        return [_skill_pack_to_entity(m) for m in result.scalars().all()]

    async def get_active(self, name: str) -> SkillPack | None:
        result = await self._session.execute(
            select(SkillPackModel)
            .where(SkillPackModel.name == name)
            .where(SkillPackModel.status == "active")
        )
        model = result.scalar_one_or_none()
        return _skill_pack_to_entity(model) if model is not None else None

    async def set_status(
        self,
        pack_id: str,
        *,
        status: str,
        promoted_at: datetime | None = None,
    ) -> SkillPack | None:
        result = await self._session.execute(
            select(SkillPackModel).where(SkillPackModel.id == pack_id)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        model.status = status
        model.promoted_at = promoted_at
        await self._session.flush()
        return _skill_pack_to_entity(model)


class PostgresSkillInvocationRepository:
    """``SkillInvocationRepository`` backed by ``agent.skill_invocations``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, invocation: SkillInvocation) -> SkillInvocation:
        model = SkillInvocationModel(
            engagement_id=uuid.UUID(invocation.engagement_id),
            run_id=uuid.UUID(invocation.run_id),
            skill_name=invocation.skill_name,
            skill_version=invocation.skill_version,
            status=invocation.status,
            result_summary=invocation.result_summary,
        )
        self._session.add(model)
        await self._session.flush()
        return _skill_invocation_to_entity(model)

    async def list_for_run(self, run_id: str) -> list[SkillInvocation]:
        result = await self._session.execute(
            select(SkillInvocationModel)
            .where(SkillInvocationModel.run_id == run_id)
            .order_by(SkillInvocationModel.created_at.asc())
        )
        return [_skill_invocation_to_entity(m) for m in result.scalars().all()]


class PostgresHookEventRepository:
    """``HookEventRepository`` backed by ``agent.hook_events``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, event: HookEvent) -> HookEvent:
        model = HookEventModel(
            engagement_id=uuid.UUID(event.engagement_id),
            run_id=uuid.UUID(event.run_id) if event.run_id is not None else None,
            hook=event.hook.value,
            action=event.action,
            passed=event.passed,
            detail=event.detail,
        )
        self._session.add(model)
        await self._session.flush()
        return _hook_event_to_entity(model)

    async def list_for_engagement(self, engagement_id: str) -> list[HookEvent]:
        result = await self._session.execute(
            select(HookEventModel)
            .where(HookEventModel.engagement_id == engagement_id)
            .order_by(HookEventModel.created_at.desc())
        )
        return [_hook_event_to_entity(m) for m in result.scalars().all()]


class PostgresConstitutionRepository:
    """``ConstitutionRepository`` backed by ``agent.constitution_versions``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, version: ConstitutionVersion) -> ConstitutionVersion:
        model = ConstitutionVersionModel(
            version=version.version,
            title=version.title,
            content=version.content,
            principles=list(version.principles),
            status=version.status,
            created_by=uuid.UUID(version.created_by) if version.created_by is not None else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _constitution_to_entity(model)

    async def get_by_id(self, version_id: str) -> ConstitutionVersion | None:
        result = await self._session.execute(
            select(ConstitutionVersionModel).where(ConstitutionVersionModel.id == version_id)
        )
        model = result.scalar_one_or_none()
        return _constitution_to_entity(model) if model is not None else None

    async def list_versions(self) -> list[ConstitutionVersion]:
        result = await self._session.execute(
            select(ConstitutionVersionModel).order_by(ConstitutionVersionModel.version.desc())
        )
        return [_constitution_to_entity(m) for m in result.scalars().all()]

    async def get_active(self) -> ConstitutionVersion | None:
        result = await self._session.execute(
            select(ConstitutionVersionModel).where(ConstitutionVersionModel.status == "active")
        )
        model = result.scalar_one_or_none()
        return _constitution_to_entity(model) if model is not None else None

    async def set_status(
        self,
        version_id: str,
        *,
        status: str,
        promoted_at: datetime | None = None,
    ) -> ConstitutionVersion | None:
        result = await self._session.execute(
            select(ConstitutionVersionModel).where(ConstitutionVersionModel.id == version_id)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        model.status = status
        model.promoted_at = promoted_at
        await self._session.flush()
        return _constitution_to_entity(model)
