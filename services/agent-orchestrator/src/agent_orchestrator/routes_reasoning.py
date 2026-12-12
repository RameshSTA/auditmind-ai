"""Reasoning traces, compaction, subagents and finding challenge routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.llm_usage import UsageLedger
from agent_orchestrator.application.reasoning_service import ReasoningService
from agent_orchestrator.application.subagents import SubagentService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.reasoning import (
    RuledOut,
    SubagentRole,
    ThinkingEffort,
)
from agent_orchestrator.infrastructure.repositories import (
    PostgresKillSwitchRepository,
    PostgresRunRepository,
)
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_kill_switch_repository,
    get_reasoning_service,
    get_request_usage_ledger,
    get_run_repository,
    get_subagent_service,
    get_usage_service,
    require_engagement_member,
    require_experimental_features,
)
from agent_orchestrator.interface.schemas import (
    CompactionEventResponse,
    CompactRunRequest,
    FindingChallengeRequest,
    FindingChallengeResponse,
    ReasoningTraceResponse,
    RecordReasoningTraceRequest,
    RunSubagentRequest,
    SubagentActivityResponse,
)
from agent_orchestrator.route_roles import (  # noqa: E501
    _CAN_START_RUNS,
)
from agent_orchestrator.shared.errors import (
    KillSwitchActiveError,
    NotFoundError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_reasoning_routes(app: FastAPI) -> None:
    # --- Wave 5: transparent reasoning, subagents, skills, hooks, constitution ---

    @app.post(
        "/v1/engagements/{engagement_id}/reasoning/traces",
        tags=["reasoning"],
        status_code=201,
    )
    async def record_reasoning_trace(
        engagement_id: str,
        body: RecordReasoningTraceRequest,
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        reasoning_service: ReasoningService = Depends(get_reasoning_service),
    ) -> ReasoningTraceResponse:
        """Records one summarised reasoning trace — structured fields only
        (considered, ruled out with reasons, confidence, what would change
        the conclusion). Raw chain-of-thought is never accepted: there is
        no field for it. The per-step effort cap and the per-run thinking
        cap are enforced here, not just documented."""
        try:
            effort = ThinkingEffort(body.effort)
        except ValueError as exc:
            raise ValidationError("effort must be one of: low, medium, high, max.") from exc
        trace = await reasoning_service.record_trace(
            engagement_id=engagement_id,
            step_name=body.step_name,
            effort=effort,
            model_alias=body.model_alias,
            considered=list(body.considered),
            ruled_out=[RuledOut(claim=item.claim, reason=item.reason) for item in body.ruled_out],
            confidence=body.confidence,
            what_would_change=body.what_would_change,
            summary=body.summary,
            run_id=body.run_id,
            finding_id=body.finding_id,
            thinking_tokens=body.thinking_tokens,
        )
        return ReasoningTraceResponse.from_entity(trace)

    @app.get(
        "/v1/engagements/{engagement_id}/findings/{finding_id}/reasoning",
        tags=["reasoning"],
    )
    async def get_finding_reasoning(
        engagement_id: str,
        finding_id: str,
        _membership: str = Depends(require_engagement_member()),
        reasoning_service: ReasoningService = Depends(get_reasoning_service),
    ) -> list[ReasoningTraceResponse]:
        """The review UI's "How did Ray reason about this?" — every
        summarised trace stored with the finding, oldest first."""
        traces = await reasoning_service.traces_for_finding(finding_id)
        return [
            ReasoningTraceResponse.from_entity(t)
            for t in traces
            if t.engagement_id == engagement_id
        ]

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/reasoning",
        tags=["reasoning"],
    )
    async def get_run_reasoning(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        reasoning_service: ReasoningService = Depends(get_reasoning_service),
    ) -> list[ReasoningTraceResponse]:
        """Every summarised trace recorded for a run, oldest first."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        return [
            ReasoningTraceResponse.from_entity(t)
            for t in await reasoning_service.traces_for_run(run_id)
        ]

    @app.post(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/compact",
        dependencies=[Depends(require_experimental_features)],
        tags=["reasoning"],
        status_code=201,
    )
    async def compact_run(
        engagement_id: str,
        run_id: str,
        body: CompactRunRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        reasoning_service: ReasoningService = Depends(get_reasoning_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> CompactionEventResponse:
        """Summarise-and-continue for a long investigation: summarises the
        supplied step records and logs the compaction event. The durable
        step trace is never dropped — the compaction only records the
        handoff summary. ``tokens_before`` is the run's context size as
        the caller measured it; ``tokens_after`` is the summary's size.
        The compaction's summarise call is metered into the request ledger
        and flushed afterwards, like every other LLM call in this service."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        event = await reasoning_service.compact_run(
            engagement_id=engagement_id,
            run_id=run_id,
            steps=[
                {
                    "node_name": step.node_name,
                    "status": step.status,
                    "output_keys": list(step.output_keys),
                }
                for step in body.steps
            ],
            tokens_before=body.tokens_before,
        )
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return CompactionEventResponse.from_entity(event)

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/compactions",
        dependencies=[Depends(require_experimental_features)],
        tags=["reasoning"],
    )
    async def list_run_compactions(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        reasoning_service: ReasoningService = Depends(get_reasoning_service),
    ) -> list[CompactionEventResponse]:
        """Every compaction event for a run, oldest first."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        return [
            CompactionEventResponse.from_entity(e)
            for e in await reasoning_service.list_compactions(run_id)
        ]

    @app.post(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/subagents",
        dependencies=[Depends(require_experimental_features)],
        tags=["subagents"],
        status_code=201,
    )
    async def run_subagent(
        engagement_id: str,
        run_id: str,
        body: RunSubagentRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        subagent_service: SubagentService = Depends(get_subagent_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> SubagentActivityResponse:
        """Runs one specialist subagent (explorer / reviewer /
        adjudicator / challenger) in its own context over the supplied evidence and
        returns its summary and verdict. The subagent calls no tools —
        it works only from the evidence given. Adjudication requires
        ``adjudication_reason`` of ``high_risk`` or ``disagreement``.
        The subagent's call is metered into the request ledger and flushed
        afterwards, like every other LLM call in this service."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        try:
            role = SubagentRole(body.role)
        except ValueError as exc:
            raise ValidationError(
                "role must be one of: explorer, reviewer, adjudicator, challenger."
            ) from exc
        evidence = [
            RetrievedChunk(
                chunk_id=str(item.get("chunk_id", "")),
                document_id=str(item.get("document_id", "")),
                text=str(item.get("text", "")),
                rank=float(item.get("rank", 0.0)),
            )
            for item in body.evidence
        ]
        activity = await subagent_service.run_subagent(
            engagement_id=engagement_id,
            role=role,
            task=body.task,
            evidence=evidence,
            run_id=run_id,
            finding_id=body.finding_id,
            adjudication_reason=body.adjudication_reason,
        )
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return SubagentActivityResponse.from_entity(activity)

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/subagents",
        dependencies=[Depends(require_experimental_features)],
        tags=["subagents"],
    )
    async def list_run_subagents(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        subagent_service: SubagentService = Depends(get_subagent_service),
    ) -> list[SubagentActivityResponse]:
        """The subagent activity view for a run: every explorer /
        reviewer / adjudicator step, oldest first."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        return [
            SubagentActivityResponse.from_entity(a)
            for a in await subagent_service.activities_for_run(run_id)
        ]

    # --- Wave 8: second-model challenge on high-risk findings ---

    @app.post(
        "/v1/engagements/{engagement_id}/findings/{finding_id}/challenge",
        tags=["subagents"],
        status_code=201,
    )
    async def challenge_finding(
        engagement_id: str,
        finding_id: str,
        body: FindingChallengeRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        subagent_service: SubagentService = Depends(get_subagent_service),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> FindingChallengeResponse:
        """Cross-checks one high-risk finding with a second model (Wave 8,
        research report Q2g): the draft is challenged by ``audit-long-doc``
        (a different model from the drafter) over the engine-produced
        drivers, and a disagreement routes to the adjudicator
        (``audit-escalation``). Agreement, disagreement and the challenge's
        reasoning summary are stored with the finding as subagent
        activities — the UI reads them back from the GET endpoint below.
        Only ``high`` / ``critical`` findings may be challenged; the
        kill-switch halts the challenge like any other LLM call. The
        challenge's calls are metered into the request ledger and flushed
        afterwards, like every other LLM call in this service."""
        if await kill_switch.is_active():
            raise KillSwitchActiveError(
                "The kill-switch is active: finding challenges are halted " "by an admin."
            )
        challenge, adjudication = await subagent_service.challenge_finding(
            engagement_id=engagement_id,
            finding_id=finding_id,
            draft_text=body.draft_text,
            drivers=list(body.drivers),
            severity=body.severity,
            draft_model_alias=body.draft_model_alias,
            run_id=body.run_id,
        )
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return FindingChallengeResponse(
            challenge=SubagentActivityResponse.from_entity(challenge),
            adjudication=(
                SubagentActivityResponse.from_entity(adjudication)
                if adjudication is not None
                else None
            ),
            routed_to_adjudicator=adjudication is not None,
        )

    @app.get(
        "/v1/engagements/{engagement_id}/findings/{finding_id}/challenges",
        tags=["subagents"],
    )
    async def list_finding_challenges(
        engagement_id: str,
        finding_id: str,
        _membership: str = Depends(require_engagement_member()),
        subagent_service: SubagentService = Depends(get_subagent_service),
    ) -> list[SubagentActivityResponse]:
        """The challenge history for one finding: every challenger and
        adjudicator step stored against it, oldest first — what the
        finding's challenge panel renders."""
        return [
            SubagentActivityResponse.from_entity(a)
            for a in await subagent_service.challenges_for_finding(
                engagement_id=engagement_id, finding_id=finding_id
            )
        ]
