"""Evals, standing cases, AI config and guardrails routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.ai_config_service import AiConfigService
from agent_orchestrator.application.budget_guard import BudgetGuard
from agent_orchestrator.application.eval_service import (
    EvalCase,
    EvalRunService,
    summarize_eval_runs_by_model,
)
from agent_orchestrator.application.guardrail_service import GuardrailService
from agent_orchestrator.application.prompt_adapters import provider_for_alias
from agent_orchestrator.application.standing_eval import (
    StandingEvalRunner,
    load_standing_cases,
)
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.infrastructure.repositories import (
    PostgresKillSwitchRepository,
)
from agent_orchestrator.interface.dependencies import (
    build_standing_answerer,
    get_ai_config_service,
    get_budget_guard,
    get_current_db_user_id,
    get_eval_run_service,
    get_gateway_providers,
    get_guardrail_service,
    get_kill_switch_repository,
    get_llm_client,
    get_standing_eval_runner,
    get_valid_model_aliases,
    require_engagement_member,
)
from agent_orchestrator.interface.schemas import (
    AiConfigResponse,
    EvalRunResponse,
    GuardrailTestRequest,
    GuardrailTestResponse,
    ModelEvalSummaryResponse,
    RunEvalsRequest,
    StandingCaseResponse,
    StandingEvalRunResponse,
    StandingRunRequest,
    UpdateAiConfigRequest,
)
from agent_orchestrator.route_roles import (  # noqa: E501
    _CAN_MANAGE_AI_CONFIG,
    _CAN_START_RUNS,
)
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.errors import (
    NotFoundError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_evals_routes(app: FastAPI) -> None:
    @app.post("/v1/engagements/{engagement_id}/evals/run", tags=["evaluation"], status_code=201)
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

    @app.get("/v1/engagements/{engagement_id}/evals/standing-cases", tags=["evaluation"])
    async def list_standing_cases(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
    ) -> list[StandingCaseResponse]:
        """The standing Q&A evaluation set itself — the test set is
        customer-visible, so the user can see exactly what the published
        numbers are measured against (the cases are fixed, seeded from the
        sample documents, and versioned in ``tests/eval/standing_cases.json``)."""
        return [
            StandingCaseResponse(
                case_id=case.case_id,
                query=case.query,
                query_type=case.query_type,
                description=case.description,
                expected_fragments=list(case.expected_fragments),
                expected_answer_fragments=list(case.expected_answer_fragments),
            )
            for case in load_standing_cases()
        ]

    @app.post(
        "/v1/engagements/{engagement_id}/evals/standing/run",
        tags=["evaluation"],
        status_code=201,
    )
    async def run_standing_evals(
        engagement_id: str,
        body: StandingRunRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        runner: StandingEvalRunner = Depends(get_standing_eval_runner),
        ai_config_service: AiConfigService = Depends(get_ai_config_service),
        llm_client: LlmClient = Depends(get_llm_client),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
        valid_models: frozenset[str] = Depends(get_valid_model_aliases),
        providers: dict[str, dict[str, str]] = Depends(get_gateway_providers),
        budget_guard: BudgetGuard = Depends(get_budget_guard),
    ) -> StandingEvalRunResponse:
        """Runs the standing set against the real hybrid search and the real
        (guarded) LLM answerer, under the engagement's AI settings — the
        config's primary model answers and the config's top_k is the retrieval
        depth unless the request overrides it — embeds the rule-engine numbers
        from apps/api, and persists the run. An answer is unavailable when no
        provider is configured, the kill-switch is active, or a guardrail
        blocks — the run still completes with the retrieval numbers and
        ``answer_available: false``. ``model_alias`` + ``eval_mode`` run the set
        under a challenger in shadow/canary mode without changing the config;
        only a champion-mode run under the configured primary model clears the
        config's ``eval_pending`` flag, so the published numbers are the ones
        measured under the current settings."""
        if body.eval_mode not in ("champion", "shadow", "canary"):
            raise ValidationError(
                "eval_mode must be 'champion', 'shadow' or 'canary'; " f"got {body.eval_mode!r}."
            )
        if body.model_alias is not None and body.model_alias not in valid_models:
            raise ValidationError(
                f"model_alias must be a model alias from the gateway config "
                f"({', '.join(sorted(valid_models)) or 'none configured'}); "
                f"got {body.model_alias!r}."
            )
        config = await ai_config_service.get_config(engagement_id)
        # A standing eval is a spend-heavy run (8 model calls): refuse it up front when the
        # engagement's daily budget is already spent — the hard cap applies to evals too,
        # and it fails closed on unpriceable spend (a missing gateway price is a config
        # mistake, not a free run).
        if config.daily_budget_usd is not None:
            await budget_guard.check(engagement_id, daily_budget_usd=config.daily_budget_usd)
        halted = await kill_switch.is_active()
        run_model = body.model_alias or config.model_primary
        answerer = build_standing_answerer(
            llm_client,
            halted=halted,
            model=run_model,
            residency=config.data_residency,
            provider=provider_for_alias(run_model, providers),
        )
        run = await runner.run(
            engagement_id=engagement_id,
            top_k=body.top_k if body.top_k is not None else config.top_k,
            created_by=user_id,
            answer=answerer,
            model_alias=run_model,
            eval_mode=body.eval_mode,
        )
        if body.eval_mode == "champion" and run_model == config.model_primary:
            await ai_config_service.mark_eval_completed(engagement_id, run.id)
        return StandingEvalRunResponse.from_entity(run)

    @app.get("/v1/engagements/{engagement_id}/evals/by-model", tags=["evaluation"])
    async def get_evals_by_model(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        eval_run_service: EvalRunService = Depends(get_eval_run_service),
    ) -> list[ModelEvalSummaryResponse]:
        """Per-model evaluation reporting — the A/B comparison: one row per model alias the
        engagement has eval runs for (``unlabelled`` for runs recorded before Wave 1), with
        pass rate, citation precision/recall, abstention rate, cost per task and latency."""
        runs = await eval_run_service.list_runs(engagement_id)
        return [
            ModelEvalSummaryResponse(**summary) for summary in summarize_eval_runs_by_model(runs)
        ]

    @app.get("/v1/engagements/{engagement_id}/ai-config", tags=["ai-config"])
    async def get_ai_config(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        ai_config_service: AiConfigService = Depends(get_ai_config_service),
    ) -> AiConfigResponse:
        """The engagement's AI settings (model choice, retrieval depth,
        guardrail strictness, temperature, daily spend limit) — the safe
        defaults when no row has been stored yet. ``eval_pending`` is true
        from a settings change until the next standing-eval run completes."""
        config = await ai_config_service.get_config(engagement_id)
        return AiConfigResponse.from_entity(config)

    @app.put("/v1/engagements/{engagement_id}/ai-config", tags=["ai-config"])
    async def update_ai_config(
        engagement_id: str,
        body: UpdateAiConfigRequest,
        _membership: str = Depends(require_engagement_member(*_CAN_MANAGE_AI_CONFIG)),
        ai_config_service: AiConfigService = Depends(get_ai_config_service),
    ) -> AiConfigResponse:
        """Changes the engagement's AI settings (partial update — only the
        fields supplied change). Any actual change marks the evaluation as
        pending a re-run (``eval_pending: true``): the published numbers
        predate the new settings until the next standing-eval run completes
        (``POST .../evals/standing/run``, or the UI's re-run button). Model
        aliases are validated against the gateway config's own alias list."""
        config = await ai_config_service.update_config(
            engagement_id,
            model_primary=body.model_primary,
            model_fast=body.model_fast,
            top_k=body.top_k,
            guardrail_strictness=body.guardrail_strictness,
            temperature=body.temperature,
            daily_budget_usd=body.daily_budget_usd,
            clear_daily_budget_usd=body.clear_daily_budget_usd,
            model_rag=body.model_rag,
            model_orchestration=body.model_orchestration,
            model_classification=body.model_classification,
            model_adjudication=body.model_adjudication,
            model_report=body.model_report,
            clear_task_models=body.clear_task_models,
            data_residency=body.data_residency,
        )
        return AiConfigResponse.from_entity(config)

    @app.get("/v1/engagements/{engagement_id}/evals/standing/latest", tags=["evaluation"])
    async def get_latest_standing_eval(
        engagement_id: str,
        _membership: str = Depends(require_engagement_member()),
        eval_run_service: EvalRunService = Depends(get_eval_run_service),
    ) -> StandingEvalRunResponse:
        """The most recent standing-eval run for this engagement (what the UI
        panel and the generated reports render). 404 until one has been run."""
        runs = await eval_run_service.list_runs(engagement_id)
        for run in runs:
            if run.aggregate.get("eval_kind") == "standing":
                return StandingEvalRunResponse.from_entity(run)
        raise NotFoundError(f"No standing eval run on engagement {engagement_id} yet.")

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
