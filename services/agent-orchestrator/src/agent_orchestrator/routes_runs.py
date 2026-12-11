"""Agent roles, runs, HITL and kill switch routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.llm_usage import UsageLedger
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.provenance import ProvenanceService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.domain.agents import ROLE_DEFINITIONS, HitlDecision
from agent_orchestrator.infrastructure.repositories import (
    PostgresHitlRepository,
    PostgresKillSwitchRepository,
    PostgresRunRepository,
    PostgresStepRepository,
)
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_hitl_repository,
    get_kill_switch_repository,
    get_orchestration_service,
    get_provenance_service,
    get_request_usage_ledger,
    get_run_repository,
    get_step_repository,
    get_usage_service,
    require_admin,
    require_engagement_member,
)
from agent_orchestrator.interface.schemas import (
    AgentRoleResponse,
    HitlInterruptResponse,
    KillRunRequest,
    KillRunResponse,
    KillSwitchStateResponse,
    ResolveHitlRequest,
    RunProvenanceResponse,
    RunResponse,
    RunStepResponse,
    SetKillSwitchRequest,
    StartRunRequest,
)
from agent_orchestrator.route_roles import (  # noqa: E501
    _CAN_RESOLVE_HITL,
    _CAN_START_RUNS,
)
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.errors import (
    NotFoundError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_runs_routes(app: FastAPI) -> None:
    @app.get("/v1/agent-roles", tags=["agent-runs"])
    async def list_agent_roles(
        _user: AuthenticatedUser = Depends(get_current_user),
    ) -> list[AgentRoleResponse]:
        """The multi-agent runtime's role registry: every role, what it does,
        whether it reasons with a model, and which tools it may call. The
        ``prompt_key`` is the key the versioned prompt store uses for the
        role's active system prompt (``GET /v1/prompts``)."""
        return [
            AgentRoleResponse(
                role=d.role.value,
                name=d.name,
                description=d.description,
                calls_llm=d.calls_llm,
                tools=list(d.tools),
                prompt_key=d.role.value,
            )
            for d in ROLE_DEFINITIONS
        ]

    @app.post("/v1/engagements/{engagement_id}/agent-runs", tags=["agent-runs"], status_code=201)
    async def start_run(
        engagement_id: str,
        body: StartRunRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> RunResponse:
        """Starts a new agent run and drives it to its first stopping point — the HITL interrupt
        in a configured environment, or a typed 503 if no model provider is configured (see
        ``application/orchestrator.py``).

        After the graph reaches its stopping point, the request's usage ledger
        (every node LLM call, metered by ``MeteredLlmClient``) is flushed to
        ``agent.llm_usage`` — best-effort, so a flush failure never fails the
        run itself.
        """
        run = await orchestration_service.start_run(
            engagement_id=engagement_id,
            use_case=body.use_case,
            task=body.task,
            initiated_by=user_id,
        )
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return RunResponse.from_entity(run)

    @app.get("/v1/engagements/{engagement_id}/agent-runs", tags=["agent-runs"])
    async def list_runs(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
    ) -> list[RunResponse]:
        """Lists runs for the engagement — RLS scopes the result to the caller's memberships, the
        explicit ``engagement_id`` filter narrows it further to this path's engagement."""
        runs = await run_repository.list_runs(engagement_id)
        return [RunResponse.from_entity(run) for run in runs]

    @app.get("/v1/engagements/{engagement_id}/agent-runs/{run_id}", tags=["agent-runs"])
    async def get_run(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
    ) -> RunResponse:
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        return RunResponse.from_entity(run)

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/provenance",
        tags=["agent-runs"],
    )
    async def get_run_provenance(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
        provenance_service: ProvenanceService = Depends(get_provenance_service),
    ) -> RunProvenanceResponse:
        """Everything about how one agent run was produced, in one response:
        the run, its persisted step trace, the prompt versions each node
        actually ran on (plus the versions active now), guardrail flags,
        human decisions, the graph's own evaluation score, the AI config
        snapshot the run started under (plus the current settings, labelled
        as current), the usage since the run started, and the latest
        standing-eval run. Every piece is read from persisted data; a missing
        piece is reported as missing, never synthesised."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        state_values = await orchestration_service.get_run_state(run_id)
        data = await provenance_service.get_run_provenance(
            engagement_id=engagement_id, run_id=run_id, state_values=state_values
        )
        return RunProvenanceResponse.from_provenance(data)

    @app.get("/v1/engagements/{engagement_id}/agent-runs/{run_id}/steps", tags=["agent-runs"])
    async def list_run_steps(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        step_repository: PostgresStepRepository = Depends(get_step_repository),
    ) -> list[RunStepResponse]:
        """The durable step trace for one run: every graph node that executed,
        in order, with its duration and the state keys it wrote. Node output
        *values* are never here — they stay in the LangGraph checkpoint."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        steps = await step_repository.list_steps(run_id)
        return [RunStepResponse.from_entity(s) for s in steps]

    @app.get(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/hitl-interrupts", tags=["agent-runs"]
    )
    async def list_open_interrupts(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
    ) -> list[HitlInterruptResponse]:
        """Lists a run's open (unresolved) human-review checkpoints — what a reviewing UI polls to
        find the pending decision to render."""
        interrupts = await hitl_repository.list_open_for_run(run_id)
        return [
            HitlInterruptResponse.from_entity(i)
            for i in interrupts
            if i.engagement_id == engagement_id
        ]

    @app.post(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}"
        "/hitl-interrupts/{interrupt_id}/resolve",
        tags=["agent-runs"],
    )
    async def resolve_hitl_interrupt(
        engagement_id: str,
        run_id: str,
        interrupt_id: str,
        body: ResolveHitlRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_RESOLVE_HITL)),
        hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> HitlInterruptResponse:
        """Resolves the human-in-the-loop gate — the identical governance act ``apps/api``'s
        finding confirm/reject endpoints perform, applied to an agent run's draft instead of a
        manually-authored finding. Records the reviewer's decision first (durable regardless of
        what happens next), then resumes the graph from its checkpoint with that decision. The
        resumed graph's node calls are flushed to the usage ledger afterwards."""
        interrupt = await hitl_repository.get_interrupt(interrupt_id)
        belongs_to_run = interrupt is not None and interrupt.run_id == run_id
        belongs_to_engagement = interrupt is not None and interrupt.engagement_id == engagement_id
        if not (belongs_to_run and belongs_to_engagement):
            raise NotFoundError(f"No open HITL interrupt {interrupt_id} on run {run_id}.")
        if body.decision != HitlDecision.APPROVE and not body.reason:
            raise ValidationError("A reject or edit decision requires a documented reason.")

        resolved = await hitl_repository.resolve(
            interrupt_id,
            decision=body.decision,
            reviewer_id=user_id,
            reason=body.reason,
        )
        await orchestration_service.resume_after_review(run_id=run_id, decision=body.decision)
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return HitlInterruptResponse.from_entity(resolved)

    @app.get("/v1/admin/kill-switch", tags=["admin"])
    async def get_kill_switch(
        _admin: AuthenticatedUser = Depends(require_admin),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ) -> KillSwitchStateResponse:
        """Whether agent runs and LLM calls are currently halted, and the
        latest change (who, why, when)."""
        latest = await kill_switch.latest_event()
        return KillSwitchStateResponse(
            active=latest.active if latest is not None else False,
            changed_by=latest.actor_id if latest is not None else None,
            reason=latest.reason if latest is not None else None,
            changed_at=latest.created_at if latest is not None else None,
        )

    @app.post("/v1/admin/kill-switch", tags=["admin"])
    async def set_kill_switch(
        body: SetKillSwitchRequest,
        _admin: AuthenticatedUser = Depends(require_admin),
        user_id: str = Depends(get_current_db_user_id),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
    ) -> KillSwitchStateResponse:
        """Engages or disengages the kill-switch. Engaging halts new agent
        runs, run resumes, Ray turns, and every LLM call the metered
        client would make — and force-kills every graph execution already
        mid-flight in this process (their runs are persisted as ``killed``
        with the partial step trace preserved, and named in
        ``killed_run_ids``). The change is appended to the history table, so
        who halted work and why is always auditable."""
        event = await kill_switch.record_event(
            active=body.active, actor_id=user_id, reason=body.reason.strip()
        )
        killed_run_ids: list[str] = []
        if body.active:
            killed_run_ids = await orchestration_service.kill_all_in_flight(
                actor_id=user_id, reason=body.reason.strip()
            )
        return KillSwitchStateResponse(
            active=event.active,
            changed_by=event.actor_id,
            reason=event.reason,
            changed_at=event.created_at,
            killed_run_ids=killed_run_ids,
        )

    @app.post(
        "/v1/engagements/{engagement_id}/agent-runs/{run_id}/kill",
        tags=["agent-runs"],
    )
    async def kill_run(
        engagement_id: str,
        run_id: str,
        body: KillRunRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
    ) -> KillRunResponse:
        """Force-kills one agent run — mid-flight in this process, or paused
        at the human-in-the-loop interrupt. The run is persisted as
        ``killed``, its step trace up to the kill is preserved with a
        halted ``kill_switch`` step marking the earlier steps as partial
        results, and the kill is reported into the engagement's audit trail.
        A run that already finished before the kill landed is reported as
        ``already_terminal`` with its real status, never overwritten."""
        run = await run_repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        outcome = await orchestration_service.request_kill(
            run_id=run_id, actor_id=user_id, reason=body.reason.strip()
        )
        return KillRunResponse(
            outcome=outcome.outcome, run_id=outcome.run_id, status=outcome.status
        )
