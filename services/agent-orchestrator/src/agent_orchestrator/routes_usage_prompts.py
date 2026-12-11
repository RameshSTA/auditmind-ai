"""Evaluation metrics, usage and prompt versions routes (split from main.py)."""

from __future__ import annotations

from datetime import datetime

from fastapi import Depends, FastAPI

from agent_orchestrator.application.evaluation import EvaluationService
from agent_orchestrator.application.prompt_service import PromptService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.domain.agents import AgentRole
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_evaluation_service,
    get_prompt_service,
    get_usage_service,
    require_engagement_member,
    require_prompt_manager,
)
from agent_orchestrator.interface.schemas import (
    BudgetAlertResponse,
    CreatePromptRequest,
    EvaluationMetricsResponse,
    ModelUsageSummaryResponse,
    PromptVersionResponse,
    UsageSummaryResponse,
)
from agent_orchestrator.shared.auth import AuthenticatedUser
from agent_orchestrator.shared.errors import (
    NotFoundError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_usage_prompts_routes(app: FastAPI) -> None:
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

    @app.get("/v1/engagements/{engagement_id}/usage", tags=["usage"])
    async def get_usage(
        engagement_id: str,
        since: datetime | None = None,
        _membership: str = Depends(require_engagement_member()),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> UsageSummaryResponse:
        """Persisted LLM usage for the engagement, per model (roadmap step 6).

        Reads ``agent.llm_usage`` — Ray router calls and graph node calls
        flushed at the end of each request. ``since`` bounds the window
        (ISO-8601); without it, all persisted usage is returned. Cost is
        ``None`` for any model with no caller-supplied price (unpriced, never
        zero) and the total is ``None`` unless every recorded model is priced.
        """
        summaries = await usage_service.summarize(engagement_id, since=since)
        models = [ModelUsageSummaryResponse.from_summary(s) for s in summaries.values()]
        total_cost: float | None = None
        if models:
            costs = [m.cost_usd for m in models]
            total_cost = (
                sum(c for c in costs if c is not None)
                if all(c is not None for c in costs)
                else None
            )
        return UsageSummaryResponse(
            engagement_id=engagement_id,
            since=since,
            models=models,
            total_calls=sum(m.calls for m in models),
            total_tokens=sum(m.total_tokens for m in models),
            total_cost_usd=total_cost,
        )

    @app.get("/v1/engagements/{engagement_id}/usage/budget-alert", tags=["usage"])
    async def get_budget_alert(
        engagement_id: str,
        daily_budget_usd: float | None = None,
        max_p95_latency_ms: float | None = None,
        _membership: str = Depends(require_engagement_member()),
        usage_service: UsageService = Depends(get_usage_service),
    ) -> BudgetAlertResponse:
        """Trailing-24h usage against caller-supplied thresholds (roadmap step 7).

        Alerting only — exceeding a threshold surfaces here, it never blocks
        a call. At least one threshold must be supplied; a ``None`` cost with
        a budget supplied means the spend is unknown (unpriced models), not
        under budget — read ``total_cost_usd`` before trusting
        ``budget_exceeded``.
        """
        if daily_budget_usd is None and max_p95_latency_ms is None:
            raise ValidationError(
                "Supply at least one threshold: daily_budget_usd or max_p95_latency_ms."
            )
        if daily_budget_usd is not None and daily_budget_usd < 0:
            raise ValidationError("daily_budget_usd must not be negative.")
        if max_p95_latency_ms is not None and max_p95_latency_ms < 0:
            raise ValidationError("max_p95_latency_ms must not be negative.")
        alert = await usage_service.budget_alert(
            engagement_id,
            daily_budget_usd=daily_budget_usd,
            max_p95_latency_ms=max_p95_latency_ms,
        )
        return BudgetAlertResponse.from_alert(alert)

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
