"""Composition root for the Agent Orchestration service, deployed separately from ``apps/api``.

This module's only job is wiring settings, logging, exception handlers, and routes together — it
contains no business logic of its own, the same restraint ``apps/api``'s ``main.py`` holds itself
to.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from agent_orchestrator.application.copilot_chat_service import CopilotChatService
from agent_orchestrator.application.eval_service import EvalCase, EvalRunService
from agent_orchestrator.application.evaluation import EvaluationService
from agent_orchestrator.application.guardrail_service import GuardrailService
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.prompt_service import PromptService
from agent_orchestrator.domain.agents import AgentRole, HitlDecision
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.infrastructure.checkpointer import (
    close_checkpointer,
    get_checkpointer_backend,
    init_checkpointer,
)
from agent_orchestrator.infrastructure.repositories import (
    PostgresHitlRepository,
    PostgresRunRepository,
)
from agent_orchestrator.interface.dependencies import (
    get_copilot_chat_service,
    get_current_db_user_id,
    get_eval_run_service,
    get_evaluation_service,
    get_guardrail_service,
    get_hitl_repository,
    get_orchestration_service,
    get_prompt_service,
    get_run_repository,
    require_engagement_member,
    require_prompt_manager,
)
from agent_orchestrator.interface.schemas import (
    CreatePromptRequest,
    EvalRunResponse,
    EvaluationMetricsResponse,
    GuardrailTestRequest,
    GuardrailTestResponse,
    HitlInterruptResponse,
    MessageResponse,
    PromptVersionResponse,
    ResolveCheckpointRequest,
    ResolveHitlRequest,
    RunEvalsRequest,
    RunResponse,
    SendMessageRequest,
    StartRunRequest,
)
from agent_orchestrator.shared.auth import AuthenticatedUser, JWKSClient, get_current_user
from agent_orchestrator.shared.database import get_engine
from agent_orchestrator.shared.errors import (
    AgentOrchestratorError,
    NotFoundError,
    ValidationError,
    agent_orchestrator_error_handler,
    unhandled_exception_handler,
)
from agent_orchestrator.shared.logging import configure_logging, get_logger
from agent_orchestrator.shared.settings import get_settings

logger = get_logger(__name__)

# The same two roles apps/api's finding sign-off gate restricts to — starting a run is the
# authoring act, resolving a HITL interrupt is the sign-off act, and both governance acts are
# held to the identical role matrix (domain/agents.py's HitlDecision docstring).
_CAN_START_RUNS = ("Auditor", "FraudAnalyst", "ComplianceManager")
_CAN_RESOLVE_HITL = ("Auditor", "FraudAnalyst")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Process startup/shutdown. Runs once per process, not per request or per test."""
    settings = get_settings()
    configure_logging(settings.log_level)
    app.state.jwks_client = JWKSClient(jwks_uri=settings.entra_jwks_uri)
    # Durable checkpoints: the investigation graph's HITL pauses must survive a restart,
    # so the Postgres checkpointer is initialised here (once per process) and closed on
    # shutdown. If Postgres is unreachable it falls back to the shared in-memory saver
    # with a warning — the service still boots, it just loses HITL durability.
    await init_checkpointer(settings)
    logger.info(
        "startup_complete",
        environment=settings.environment,
        llm_provider_configured=settings.llm_provider_configured,
        checkpointer_backend=get_checkpointer_backend(),
    )
    yield
    await close_checkpointer()
    logger.info("shutdown_complete")


def create_app() -> FastAPI:
    """Builds the FastAPI application. A function, not a module-level side effect, so tests can
    construct independent app instances (the same convention ``apps/api`` uses)."""
    app = FastAPI(
        title="AuditMind AI — Agent Orchestration",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_exception_handler(AgentOrchestratorError, agent_orchestrator_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)

    @app.middleware("http")
    async def bind_trace_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Binds a trace id to every log line for this request and echoes it back in the response
        header — the same contract ``apps/api`` establishes, so a trace id a caller sees from
        either service is the same kind of thing."""
        trace_id = request.headers.get("x-trace-id") or str(uuid.uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id, path=request.url.path)
        response = await call_next(request)
        response.headers["x-trace-id"] = trace_id
        # Security headers (optimisation, 29 Nov 2026) — same set as apps/api's
        # main.py, so both services present the same response contract.
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["x-frame-options"] = "DENY"
        response.headers["referrer-policy"] = "no-referrer"
        response.headers["cross-origin-opener-policy"] = "same-origin"
        return response

    @app.get("/healthz", tags=["health"])
    async def liveness() -> dict[str, str]:
        """Liveness probe: the process is up. Checks nothing else."""
        return {"status": "alive"}

    @app.get("/readyz", tags=["health"])
    async def readiness() -> JSONResponse:
        """Readiness probe: verifies the database is actually reachable."""
        try:
            engine = get_engine()
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as exc:
            logger.warning("readiness_check_failed", error=str(exc))
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    @app.get("/v1/me", tags=["identity"])
    async def whoami(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, object]:
        """Returns the caller's validated identity — an end-to-end smoke test for the auth
        middleware, mirroring ``apps/api``'s identical endpoint."""
        return {"subject": user.subject, "roles": sorted(user.roles), "tenant_id": user.tenant_id}

    @app.post("/v1/engagements/{engagement_id}/agent-runs", tags=["agent-runs"], status_code=201)
    async def start_run(
        engagement_id: str,
        body: StartRunRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        orchestration_service: OrchestrationService = Depends(get_orchestration_service),
    ) -> RunResponse:
        """Starts a new agent run and drives it to its first stopping point — the HITL interrupt
        in a configured environment, or a typed 503 if no model provider is configured (see
        ``application/orchestrator.py``)."""
        run = await orchestration_service.start_run(
            engagement_id=engagement_id,
            use_case=body.use_case,
            task=body.task,
            initiated_by=user_id,
        )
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
    ) -> HitlInterruptResponse:
        """Resolves the human-in-the-loop gate — the identical governance act ``apps/api``'s
        finding confirm/reject endpoints perform, applied to an agent run's draft instead of a
        manually-authored finding. Records the reviewer's decision first (durable regardless of
        what happens next), then resumes the graph from its checkpoint with that decision."""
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
        return HitlInterruptResponse.from_entity(resolved)

    @app.post(
        "/v1/engagements/{engagement_id}/copilot/messages", tags=["copilot"], status_code=201
    )
    async def send_copilot_message(
        engagement_id: str,
        body: SendMessageRequest,
        user_id: str = Depends(get_current_db_user_id),
        # Same role gate as starting a run directly (`_CAN_START_RUNS`): a chat message may itself
        # trigger a real investigation or a data-mutating direct action (import transactions, run
        # a scan, generate a report, ...), so it needs the same authoring rights, not the broader
        # "any member" a read-only question alone would technically need. CAE cannot chat under
        # this rule — a deliberate restriction, not an oversight.
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        copilot_chat_service: CopilotChatService = Depends(get_copilot_chat_service),
    ) -> list[MessageResponse]:
        """Sends one chat turn to AI Copilot — answers directly, invokes a direct action, or hands
        off to a real investigation, per ``CopilotChatService.send_message``'s routing."""
        messages = await copilot_chat_service.send_message(
            engagement_id=engagement_id, user_id=user_id, content=body.content
        )
        return [MessageResponse.from_entity(m) for m in messages]

    @app.get("/v1/engagements/{engagement_id}/copilot/messages", tags=["copilot"])
    async def list_copilot_messages(
        engagement_id: str,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member()),
        copilot_chat_service: CopilotChatService = Depends(get_copilot_chat_service),
    ) -> list[MessageResponse]:
        """The calling user's own private thread for this engagement — RLS (``user_id =
        current_setting(...)``) means this is never another teammate's conversation."""
        messages = await copilot_chat_service.list_messages(
            engagement_id=engagement_id, user_id=user_id
        )
        return [MessageResponse.from_entity(m) for m in messages]

    @app.post(
        "/v1/engagements/{engagement_id}/copilot/messages/{message_id}/resolve",
        tags=["copilot"],
    )
    async def resolve_copilot_checkpoint(
        engagement_id: str,
        message_id: str,
        body: ResolveCheckpointRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_RESOLVE_HITL)),
        copilot_chat_service: CopilotChatService = Depends(get_copilot_chat_service),
    ) -> MessageResponse:
        """Resolves the HITL checkpoint an earlier chat message handed off to — the same
        governance act (and the same role gate) as the standalone HITL resolve endpoint above,
        reached from the chat thread instead of a separate run-detail view."""
        resolution = await copilot_chat_service.resolve_checkpoint(
            engagement_id=engagement_id,
            user_id=user_id,
            message_id=message_id,
            decision=body.decision,
            reason=body.reason,
        )
        return MessageResponse.from_entity(resolution)

    @app.get("/v1/engagements/{engagement_id}/evaluation/metrics", tags=["evaluation"])
    async def get_evaluation_metrics(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        evaluation_service: EvaluationService = Depends(get_evaluation_service),
    ) -> EvaluationMetricsResponse:
        """Real aggregate analytics over this engagement's agent runs and HITL decisions — run
        outcome distribution overall and per use case, plus how often a human reviewer approves
        vs. rejects vs. edits an agent's draft (see ``application/evaluation.py``'s docstring for
        why this is not a golden-dataset grading harness)."""
        metrics = await evaluation_service.compute_metrics(engagement_id)
        return EvaluationMetricsResponse.from_entity(metrics)

    @app.post("/v1/prompts", tags=["prompts"], status_code=201)
    async def create_prompt_version(
        body: CreatePromptRequest,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        prompt_service: PromptService = Depends(get_prompt_service),
    ) -> PromptVersionResponse:
        """Creates a new *draft* prompt version for a role — it becomes live only via promote.
        A governance act, so writes are gated to Auditor/ComplianceManager JWT roles (prompt
        versions are global-by-role, with no engagement to check membership against)."""
        version = await prompt_service.create_version(
            role=body.role,
            content=body.content,
            model_alias=body.model_alias,
            created_by=user_id,
        )
        return PromptVersionResponse.from_entity(version)

    @app.get("/v1/prompts", tags=["prompts"])
    async def list_prompt_versions(
        role: AgentRole | None = None,
        _user_id: str = Depends(get_current_db_user_id),
        prompt_service: PromptService = Depends(get_prompt_service),
    ) -> list[PromptVersionResponse]:
        """Lists stored prompt versions, newest first — optionally narrowed to one role with
        ``?role=<role>``. The in-memory version-1 fallback is not listed: it is not a stored
        version (see ``application/prompt_service.py``)."""
        versions = await prompt_service.list_versions(role)
        return [PromptVersionResponse.from_entity(v) for v in versions]

    @app.get("/v1/prompts/{version_id}", tags=["prompts"])
    async def get_prompt_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        prompt_service: PromptService = Depends(get_prompt_service),
    ) -> PromptVersionResponse:
        """One stored prompt version by id. The ``"default-<role>"`` fallback sentinel is not a
        stored version and 404s here — use ``GET /v1/prompts?role=<role>`` to see what is live
        for a role, stored or fallback."""
        version = await prompt_service.get_version(version_id)
        if version is None:
            raise NotFoundError(f"No prompt version {version_id}.")
        return PromptVersionResponse.from_entity(version)

    @app.post("/v1/prompts/{version_id}/promote", tags=["prompts"])
    async def promote_prompt_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        prompt_service: PromptService = Depends(get_prompt_service),
    ) -> PromptVersionResponse:
        """Makes a version the role's active one, archiving the previously active version — the
        next graph run resolves its system prompts from it."""
        version = await prompt_service.promote(version_id)
        return PromptVersionResponse.from_entity(version)

    @app.post("/v1/prompts/{version_id}/rollback", tags=["prompts"])
    async def rollback_prompt_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_prompt_manager),
        prompt_service: PromptService = Depends(get_prompt_service),
    ) -> PromptVersionResponse:
        """Rollback is promote-by-another-name: the chosen (older) version becomes active and
        the current active one is archived."""
        version = await prompt_service.rollback(version_id)
        return PromptVersionResponse.from_entity(version)

    @app.post(
        "/v1/engagements/{engagement_id}/evals/run", tags=["evaluation"], status_code=201
    )
    async def run_retrieval_evals(
        engagement_id: str,
        body: RunEvalsRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        eval_run_service: EvalRunService = Depends(get_eval_run_service),
    ) -> EvalRunResponse:
        """Runs deterministic citation-hygiene evals over the supplied answer/passage cases and
        persists the run. The LLM-as-judge score runs when a provider is configured and degrades
        to ``judge_available: false`` / ``judge_score: null`` when it is not — the run still
        completes (see ``application/eval_service.py``)."""
        cases = [
            EvalCase(
                answer=case.answer,
                passages=[
                    RetrievedChunk(
                        chunk_id=passage.chunk_id,
                        document_id="",
                        text=passage.text,
                        rank=index,
                    )
                    for index, passage in enumerate(case.passages)
                ],
            )
            for case in body.cases
        ]
        run = await eval_run_service.run_evals(
            engagement_id=engagement_id, cases=cases, created_by=user_id
        )
        return EvalRunResponse.from_entity(run)

    @app.get("/v1/engagements/{engagement_id}/evals/runs", tags=["evaluation"])
    async def list_eval_runs(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        eval_run_service: EvalRunService = Depends(get_eval_run_service),
    ) -> list[EvalRunResponse]:
        """Lists this engagement's persisted eval runs, newest first."""
        runs = await eval_run_service.list_runs(engagement_id)
        return [EvalRunResponse.from_entity(r) for r in runs]

    @app.get("/v1/engagements/{engagement_id}/evals/runs/{run_id}", tags=["evaluation"])
    async def get_eval_run(
        engagement_id: str,
        run_id: str,
        _membership: str = Depends(require_engagement_member()),
        eval_run_service: EvalRunService = Depends(get_eval_run_service),
    ) -> EvalRunResponse:
        run = await eval_run_service.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No eval run {run_id} on engagement {engagement_id}.")
        return EvalRunResponse.from_entity(run)

    @app.post("/v1/guardrails/test", tags=["guardrails"])
    async def test_guardrails(
        body: GuardrailTestRequest,
        _user: AuthenticatedUser = Depends(get_current_user),
        guardrail_service: GuardrailService = Depends(get_guardrail_service),
    ) -> GuardrailTestResponse:
        """Scans one text with the same deterministic injection/PII scanners the graph's
        guardrails use — no model call, no persistence. ``blocked`` is true exactly when an
        injection pattern hits; PII is reported and redacted, never a block."""
        result = guardrail_service.test_text(body.text)
        return GuardrailTestResponse(
            blocked=result.blocked,
            redacted_text=result.redacted_text,
            pii_hits=[dict(hit) for hit in result.pii_hits],
            injection_hits=[dict(hit) for hit in result.injection_hits],
        )

    return app


app = create_app()
