"""FastAPI dependencies wiring identity, persistence, and the orchestration service into the
request lifecycle — the only layer in this service allowed to import FastAPI.

**Why this resolves identity via raw SQL against ``identity.*`` instead of importing
``apps/api``'s identity context**: the two services are separate deployables that never share a
Python package, but they share one physical database. Reading another context's tables directly
through a raw, parameterized query — never through that context's ORM class — is the exact
convention ``apps/api`` itself already uses across bounded contexts (``risk``'s
``AuditTrailRecorder`` and ``Neo4jVendorCentralitySource``); this module applies the same rule
across the service boundary.

**What this service deliberately does NOT do**: JIT-provision a new ``identity.users`` row for an
unrecognized token subject. That provisioning is ``apps/api``'s identity context's job — a caller
must already have signed into the main application at least once. A token whose subject has no
matching ``identity.users`` row is rejected here with a clear 401 rather than silently creating a
second, divergent user-provisioning path.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent_orchestrator.application.ai_config_service import AiConfigService
from agent_orchestrator.application.budget_guard import BudgetGuard
from agent_orchestrator.application.constitution import ConstitutionService
from agent_orchestrator.application.eval_service import EvalRunService
from agent_orchestrator.application.evaluation import EvaluationService
from agent_orchestrator.application.guarded_llm_client import GuardedLlmClient
from agent_orchestrator.application.guardrail_service import GuardrailService
from agent_orchestrator.application.hooks import HookRunner
from agent_orchestrator.application.llm_usage import UsageLedger
from agent_orchestrator.application.metered_llm_client import MeteredLlmClient
from agent_orchestrator.application.model_registry_service import ModelRegistryService
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.prompt_adapters import (
    STANDING_ANSWER_PROMPT,
    provider_for_alias,
    render_portable,
)
from agent_orchestrator.application.prompt_service import PromptService
from agent_orchestrator.application.provenance import ProvenanceService
from agent_orchestrator.application.ray_actions import build_ray_actions
from agent_orchestrator.application.ray_chat_service import RayChatService
from agent_orchestrator.application.reasoning_service import ReasoningService
from agent_orchestrator.application.skills_service import SkillPackService
from agent_orchestrator.application.standing_eval import StandingAnswer, StandingEvalRunner
from agent_orchestrator.application.subagents import SubagentService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.application.verbalisation_service import (
    VerbaliseAnomalyExplanationService,
)
from agent_orchestrator.application.vision_service import VisionSecondReadService
from agent_orchestrator.domain.entities import PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import (
    AuditTrailClient,
    LlmClient,
    RagApiClient,
    RayActionsApiClient,
)
from agent_orchestrator.infrastructure.api_client import HttpApiClient
from agent_orchestrator.infrastructure.checkpointer import get_checkpointer
from agent_orchestrator.infrastructure.gateway_config import (
    load_gateway_config,
    model_aliases,
    model_deployments,
    model_prices,
    model_providers,
)
from agent_orchestrator.infrastructure.llm_client import LiteLlmGatewayClient
from agent_orchestrator.infrastructure.repositories import (
    PostgresAiConfigRepository,
    PostgresCompactionEventRepository,
    PostgresConstitutionRepository,
    PostgresEvalRunRepository,
    PostgresHitlRepository,
    PostgresHookEventRepository,
    PostgresKillSwitchRepository,
    PostgresLlmModelRegistryRepository,
    PostgresMessageRepository,
    PostgresPromptVersionRepository,
    PostgresReasoningTraceRepository,
    PostgresRunRepository,
    PostgresSkillInvocationRepository,
    PostgresSkillPackRepository,
    PostgresStepRepository,
    PostgresSubagentActivityRepository,
)
from agent_orchestrator.infrastructure.usage_repository import PostgresUsageLedgerRepository
from agent_orchestrator.interface.schemas import VisionSecondReadRequest
from agent_orchestrator.shared.auth import AuthenticatedUser, get_bearer_token, get_current_user
from agent_orchestrator.shared.database import get_db_session, set_rls_user_context
from agent_orchestrator.shared.errors import (
    AuthenticationError,
    AuthorizationError,
    RateLimitError,
)
from agent_orchestrator.shared.rate_limit import default_limiter
from agent_orchestrator.shared.settings import Settings, get_settings


async def _enforce_user_rate_limit(*, user_id: str, settings: Settings) -> None:
    """Per-user bucket — runs after the token is validated and resolved to a
    DB user, so the key is a verified id. Raises the typed 429."""
    if not settings.rate_limit_enabled:
        return
    key = f"user:{user_id}"
    if not await default_limiter.allow(key, limit=settings.rate_limit_per_user_per_minute):
        retry_after = await default_limiter.retry_after_seconds(key)
        raise RateLimitError(
            f"Rate limit exceeded for this user ({settings.rate_limit_per_user_per_minute} "
            "requests/minute). Slow down and retry.",
            retry_after_seconds=retry_after,
        )


async def _enforce_engagement_rate_limit(*, engagement_id: str, settings: Settings) -> None:
    """Per-engagement bucket — enforced only after membership is verified."""
    if not settings.rate_limit_enabled:
        return
    key = f"engagement:{engagement_id}"
    if not await default_limiter.allow(key, limit=settings.rate_limit_per_engagement_per_minute):
        retry_after = await default_limiter.retry_after_seconds(key)
        raise RateLimitError(
            f"Rate limit exceeded for this engagement "
            f"({settings.rate_limit_per_engagement_per_minute} requests/minute). "
            "Slow down and retry.",
            retry_after_seconds=retry_after,
        )


async def get_current_db_user_id(
    auth_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> str:
    """Resolves the validated token subject to an existing ``identity.users`` id, then binds the
    Row-Level Security context for every subsequent query in this request's transaction — the same
    ``set_rls_user_context`` call, against the same session variable, every engagement-scoped
    table in the platform relies on.
    """
    result = await session.execute(
        text("SELECT id FROM identity.users WHERE entra_object_id = :oid"),
        {"oid": auth_user.subject},
    )
    user_id = result.scalar_one_or_none()
    if user_id is None:
        raise AuthenticationError(
            "No local identity found for this token. Sign in to the main AuditMind AI application "
            "at least once before starting an agent run."
        )
    user_id_str = str(user_id)
    await _enforce_user_rate_limit(user_id=user_id_str, settings=settings)
    await set_rls_user_context(session, user_id=user_id_str)
    return user_id_str


async def _check_engagement_membership(
    *,
    engagement_id: str,
    user_id: str,
    session: AsyncSession,
    settings: Settings,
    allowed_roles: tuple[str, ...] = (),
) -> str:
    """The membership check itself, shared by the path-param factory below and
    the body-scoped vision dependency: re-checks membership against the
    database on every request — engagement scope is never trusted from the
    JWT — then enforces the per-engagement rate limit."""
    result = await session.execute(
        text(
            "SELECT role FROM identity.engagement_members "
            "WHERE engagement_id = :engagement_id AND user_id = :user_id"
        ),
        {"engagement_id": engagement_id, "user_id": user_id},
    )
    role = result.scalar_one_or_none()
    if role is None:
        raise AuthorizationError(f"You are not a member of engagement {engagement_id}.")
    if allowed_roles and role not in allowed_roles:
        required = ", ".join(sorted(allowed_roles))
        raise AuthorizationError(f"This action requires one of these roles: {required}.")
    await _enforce_engagement_rate_limit(engagement_id=engagement_id, settings=settings)
    return str(role)


def require_engagement_member(
    *allowed_roles: str,
) -> Callable[..., Coroutine[Any, Any, str]]:
    """FastAPI dependency factory: re-checks engagement membership against the database on every
    request — engagement scope is never trusted from the JWT. Relies on FastAPI's path-parameter
    injection — the route this is used on must declare ``{engagement_id}``.

    Usage: ``Depends(require_engagement_member())`` for "any member", or
    ``Depends(require_engagement_member("Auditor", "FraudAnalyst"))`` to additionally restrict by
    role — the same two roles ``apps/api``'s finding sign-off gate restricts to, since an agent
    run's HITL approval is the identical governance act (``domain/agents.py``'s ``HitlDecision``
    docstring).
    """

    async def _check(
        engagement_id: str,
        user_id: str = Depends(get_current_db_user_id),
        session: AsyncSession = Depends(get_db_session),
        settings: Settings = Depends(get_settings),
    ) -> str:
        return await _check_engagement_membership(
            engagement_id=engagement_id,
            user_id=user_id,
            session=session,
            settings=settings,
            allowed_roles=allowed_roles,
        )

    return _check


def require_body_engagement_member(
    *allowed_roles: str,
) -> Callable[..., Coroutine[Any, Any, str]]:
    """The membership check for routes whose engagement lives in the request
    body, not the path — the vision second-read endpoint (``POST
    /v1/vision/second-read``) is the one such route, because the Wave 7
    gateway contract fixes that path with no ``{engagement_id}`` segment.
    Reads the engagement from the parsed body (FastAPI parses the body once
    and shares it between the route and this dependency) and runs the same
    database check as :func:`require_engagement_member`."""

    async def _check(
        body: VisionSecondReadRequest,
        user_id: str = Depends(get_current_db_user_id),
        session: AsyncSession = Depends(get_db_session),
        settings: Settings = Depends(get_settings),
    ) -> str:
        return await _check_engagement_membership(
            engagement_id=body.engagement_id,
            user_id=user_id,
            session=session,
            settings=settings,
            allowed_roles=allowed_roles,
        )

    return _check


def get_run_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresRunRepository:
    return PostgresRunRepository(session)


def get_hitl_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresHitlRepository:
    return PostgresHitlRepository(session)


def get_message_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresMessageRepository:
    return PostgresMessageRepository(session)


def get_prompt_version_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresPromptVersionRepository:
    return PostgresPromptVersionRepository(session)


def get_eval_run_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresEvalRunRepository:
    return PostgresEvalRunRepository(session)


def get_step_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresStepRepository:
    return PostgresStepRepository(session)


def get_kill_switch_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresKillSwitchRepository:
    return PostgresKillSwitchRepository(session)


# The roles allowed to *write* prompt versions. Prompt versions are global-by-role (no
# engagement to be a member of), so this gates on the coarse JWT role claims — the same claims
# `shared/auth.py` already trusts — rather than on `require_engagement_member`, which needs an
# engagement_id path parameter. Reads are open to any authenticated user.
_CAN_MANAGE_PROMPTS = ("Auditor", "ComplianceManager")


def require_admin(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """FastAPI dependency: the kill-switch is an operator act, held to the
    Admin JWT role only — the same coarse role claim ``apps/api``'s admin
    ping gates on."""
    if "Admin" not in user.roles:
        raise AuthorizationError("The kill-switch requires the Admin role.")
    return user


def require_prompt_manager(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """FastAPI dependency: prompt-version writes are a governance act, held to the same two
    roles apps/api's finding sign-off gate restricts to (minus FraudAnalyst — prompt wording is
    a compliance/governance decision, not a fraud-triage one)."""
    if not set(_CAN_MANAGE_PROMPTS) & set(user.roles):
        required = ", ".join(sorted(_CAN_MANAGE_PROMPTS))
        raise AuthorizationError(
            f"Managing prompt versions requires one of these roles: {required}."
        )
    return user


def require_model_manager(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """FastAPI dependency: model-registry writes are a governance act, held to the same two
    roles prompt-version writes are (Auditor / ComplianceManager) — a model promotion changes
    what every engagement's AI runs on, so it is not a run-starter's decision."""
    if not set(_CAN_MANAGE_PROMPTS) & set(user.roles):
        required = ", ".join(sorted(_CAN_MANAGE_PROMPTS))
        raise AuthorizationError(
            f"Managing model versions requires one of these roles: {required}."
        )
    return user


def get_model_registry_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresLlmModelRegistryRepository:
    return PostgresLlmModelRegistryRepository(session)


def get_gateway_model_ids(
    settings: Settings = Depends(get_settings),
) -> dict[str, list[str]]:
    """Per-alias vendor model ids from the gateway config — what the registry's
    ``gateway_match`` compares the pinned id against."""
    return model_deployments(load_gateway_config(settings.litellm_config_path))


def get_model_registry_service(
    repository: PostgresLlmModelRegistryRepository = Depends(get_model_registry_repository),
    settings: Settings = Depends(get_settings),
) -> ModelRegistryService:
    """The registry service, validating new versions against the gateway config's own alias
    list so the registry and the gateway cannot drift into naming different models."""
    valid_aliases = model_aliases(load_gateway_config(settings.litellm_config_path))
    return ModelRegistryService(repository=repository, valid_aliases=valid_aliases)


def get_prompt_service(
    repository: PostgresPromptVersionRepository = Depends(get_prompt_version_repository),
) -> PromptService:
    return PromptService(repository=repository)


def get_guardrail_service() -> GuardrailService:
    """Stateless — no repository, no client — so this is a plain constructor, kept as a
    dependency only so tests can override it the same way they override every other service."""
    return GuardrailService()


def get_api_client(
    bearer_token: str = Depends(get_bearer_token),
    settings: Settings = Depends(get_settings),
) -> RagApiClient:
    """The RAG tool client, bound to the *caller's own* bearer token — apps/api sees exactly the
    identity that started this run, and its RLS/engagement-membership checks enforce access there
    the same way they would for a browser request. This service never mints or holds a service
    credential of its own for these calls."""
    return HttpApiClient(base_url=settings.core_api_base_url, bearer_token=bearer_token)


def get_audit_trail_client(
    bearer_token: str = Depends(get_bearer_token),
    settings: Settings = Depends(get_settings),
) -> AuditTrailClient:
    """The same ``HttpApiClient`` adapter as ``get_api_client``, under the
    narrower port the audit bridge actually needs — its own dependency (rather
    than reusing ``get_api_client``'s ``RagApiClient``-typed return) so the
    port a caller depends on matches exactly the one method it uses, not the
    graph's separate RAG tool surface. Same bearer-token forwarding, same
    "this service mints no credential of its own" model either way."""
    return HttpApiClient(base_url=settings.core_api_base_url, bearer_token=bearer_token)


def get_ray_actions_api_client(
    bearer_token: str = Depends(get_bearer_token),
    settings: Settings = Depends(get_settings),
) -> RayActionsApiClient:
    """The same ``HttpApiClient`` adapter as ``get_api_client``, under the narrower port AI
    Ray's direct actions actually need — its own dependency (rather than reusing
    ``get_api_client``'s ``RagApiClient``-typed return) so the port a caller depends on matches
    exactly the six methods it uses, not the graph's separate RAG tool surface. Same bearer-token
    forwarding, same "this service mints no credential of its own" model either way.
    """
    return HttpApiClient(base_url=settings.core_api_base_url, bearer_token=bearer_token)


def get_llm_client(settings: Settings = Depends(get_settings)) -> LlmClient:
    """The real LiteLLM gateway adapter — its own dependency (not inlined into
    ``get_orchestration_service``) specifically so tests can override *only* this piece with a
    fake and still exercise the real request-scoped session/repositories underneath it (the HTTP
    integration tests do exactly this — no model provider API key exists in this environment, so
    a live call is genuinely unverifiable without one).
    """
    router_config = load_gateway_config(settings.litellm_config_path)
    return LiteLlmGatewayClient(router_config=router_config)


def get_gateway_providers(
    settings: Settings = Depends(get_settings),
) -> dict[str, dict[str, str]]:
    """The gateway config's ``providers:`` section — per-alias provider metadata, what the
    prompt adapters and the judge resolve a provider family from."""
    return model_providers(load_gateway_config(settings.litellm_config_path))


async def get_eval_run_service(
    repository: PostgresEvalRunRepository = Depends(get_eval_run_repository),
    llm_client: LlmClient = Depends(get_llm_client),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    settings: Settings = Depends(get_settings),
    providers: dict[str, dict[str, str]] = Depends(get_gateway_providers),
) -> EvalRunService:
    """The eval-run service with the real gateway client: the judge step runs when a provider
    is configured and degrades to ``judge_available: false`` when it is not (see
    ``application/eval_service.py``) — the service never fails a run for want of a key.

    The judge client is guarded (kill-switch + injection/PII screening) like every
    other LLM entry point — a halted judge degrades to ``judge_available: false``
    rather than failing the run (see ``EvalRunService._judge_score``).
    """
    halted = await kill_switch.is_active()
    return EvalRunService(
        repository=repository,
        llm_client=GuardedLlmClient(llm_client, halted=halted),
        default_model=settings.default_model,
        provider=provider_for_alias(settings.default_model, providers),
    )


# The standing-eval answerer's fixed prompt — versioned by label, not by the
# prompt store: it is an evaluation harness prompt, not an agent role prompt,
# so it does not go through the role-prompt governance flow.
_STANDING_ANSWER_SYSTEM_PROMPT = (
    "You are an audit assistant. Answer only from the passages below. "
    "Put a [chunk:<id>] citation after every sentence that uses a passage. "
    "If no passage supports an answer, say so explicitly."
)


def build_standing_answerer(
    llm_client: LlmClient,
    *,
    halted: bool,
    model: str,
    residency: str | None = None,
    provider: str | None = None,
) -> Callable[[str, list[RetrievedChunk]], Awaitable[StandingAnswer | None]]:
    """The standing-eval answerer bound to one model: a guarded (kill-switch
    + injection/PII screened) call that answers only from the retrieved
    passages, citing ``[chunk:<id>]`` after every sentence that uses one.
    The route builds one per run from the engagement's configured primary
    model, so a config change re-runs the set under the new model. The system prompt is
    the portable skeleton (``application/prompt_adapters.py``) rendered for the model's
    provider family — the same abstain-and-cite behaviour under Sonnet, Gemini or GPT-6.
    """
    guarded = GuardedLlmClient(llm_client, halted=halted)
    rendered = render_portable(STANDING_ANSWER_PROMPT, provider)

    async def _answer(query: str, chunks: list[RetrievedChunk]) -> StandingAnswer | None:
        passages = (
            "\n\n".join(f"[chunk:{c.chunk_id}] {c.text}" for c in chunks)
            if chunks
            else "No passages were found for this question."
        )
        # The question goes last in the user turn (the Gemini convention the adapter
        # documents); for OpenAI the developer message carries Role + Refusal first.
        messages = [PromptMessage(role="system", content=rendered.system)]
        if rendered.developer is not None:
            messages.insert(0, PromptMessage(role="developer", content=rendered.developer))
        messages.append(
            PromptMessage(
                role="user",
                content=f"Question: {query}\n\nPassages:\n{passages}",
            )
        )
        response = await guarded.complete(
            messages=messages,
            model=model,
            residency=residency,
        )
        return StandingAnswer(
            text=response.text,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            model_alias=response.model,
            fallback_used=response.fallback_used,
        )

    return _answer


async def get_standing_eval_runner(
    repository: PostgresEvalRunRepository = Depends(get_eval_run_repository),
    api_client: RagApiClient = Depends(get_api_client),
    llm_client: LlmClient = Depends(get_llm_client),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    settings: Settings = Depends(get_settings),
    providers: dict[str, dict[str, str]] = Depends(get_gateway_providers),
) -> StandingEvalRunner:
    """The standing-eval runner wired to the real hybrid search, the real
    (guarded) LLM answerer, and apps/api's per-rule standing-eval numbers —
    the same runner the AI-config change path re-uses, so a config change
    re-runs exactly the evaluation the UI shows. The constructor-wired
    answerer uses the service default model; the route overrides it per run
    with the engagement's configured primary model (see
    ``build_standing_answerer``)."""
    halted = await kill_switch.is_active()

    async def _rule_metrics(engagement_id: str) -> dict[str, Any] | None:
        return await api_client.get_standing_eval(engagement_id=engagement_id)

    return StandingEvalRunner(
        repository=repository,
        retrieve=api_client.hybrid_search,
        answer=build_standing_answerer(
            llm_client,
            halted=halted,
            model=settings.default_model,
            provider=provider_for_alias(settings.default_model, providers),
        ),
        rule_metrics=_rule_metrics,
        model_alias=settings.default_model,
        prices_per_million=model_prices(load_gateway_config(settings.litellm_config_path)),
    )


def get_request_usage_ledger() -> UsageLedger:
    """One in-memory usage ledger per request.

    FastAPI caches dependencies within a single request, so the Ray
    service, the metered LLM client inside the orchestration service, and
    the route handler that flushes all share this one instance — every LLM
    call the request makes lands in the same ledger, and the flush at the
    end of the request persists exactly those calls. A fresh ledger per
    request (not a process-wide one) is what keeps one user's usage out of
    another user's flush.
    """
    return UsageLedger()


def get_usage_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresUsageLedgerRepository:
    return PostgresUsageLedgerRepository(session)


def get_usage_service(
    repository: PostgresUsageLedgerRepository = Depends(get_usage_repository),
) -> UsageService:
    return UsageService(repository)


def get_ai_config_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresAiConfigRepository:
    return PostgresAiConfigRepository(session)


def get_model_prices(
    settings: Settings = Depends(get_settings),
) -> dict[str, tuple[float, float]]:
    """Per-alias (input, output) prices from the gateway config's ``pricing:``
    section — the prices the spend limit budgets against. A missing section
    means every model is unpriced and the limit cannot block (unknown cost
    allows and logs; see ``OrchestrationService._enforce_budget``)."""
    return model_prices(load_gateway_config(settings.litellm_config_path))


def get_budget_guard(
    usage_service: UsageService = Depends(get_usage_service),
    prices_per_million: dict[str, tuple[float, float]] = Depends(get_model_prices),
) -> BudgetGuard:
    """The hard budget cap, shared by the standing-eval route and the orchestration service
    (both read the same persisted ledger, so a run that already spent the budget cannot
    start another spend-heavy eval)."""
    return BudgetGuard(usage_service, prices_per_million=prices_per_million)


def get_valid_model_aliases(
    settings: Settings = Depends(get_settings),
) -> frozenset[str]:
    """The gateway config's alias list — what model-choice validation checks against."""
    return model_aliases(load_gateway_config(settings.litellm_config_path))


def get_ai_config_service(
    repository: PostgresAiConfigRepository = Depends(get_ai_config_repository),
    settings: Settings = Depends(get_settings),
) -> AiConfigService:
    """The per-engagement AI settings service, validating model choices
    against the gateway config's own alias list."""
    valid_models = model_aliases(load_gateway_config(settings.litellm_config_path))
    return AiConfigService(repository=repository, valid_models=valid_models)


def get_provenance_service(
    run_repository: PostgresRunRepository = Depends(get_run_repository),
    step_repository: PostgresStepRepository = Depends(get_step_repository),
    hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
    prompt_service: PromptService = Depends(get_prompt_service),
    eval_run_service: EvalRunService = Depends(get_eval_run_service),
    usage_service: UsageService = Depends(get_usage_service),
    ai_config_service: AiConfigService = Depends(get_ai_config_service),
    prices_per_million: dict[str, tuple[float, float]] = Depends(get_model_prices),
) -> ProvenanceService:
    """The read-only run-provenance assembly — every piece it shows is
    already persisted (run row, step trace, checkpoint state, HITL
    decisions, usage ledger, prompt store, eval runs)."""
    return ProvenanceService(
        run_repository=run_repository,
        step_repository=step_repository,
        hitl_repository=hitl_repository,
        prompt_service=prompt_service,
        eval_run_service=eval_run_service,
        usage_service=usage_service,
        ai_config_service=ai_config_service,
        prices_per_million=prices_per_million,
    )


# --- Wave 5: transparent reasoning, subagents, skills, hooks, constitution ---


def get_reasoning_trace_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresReasoningTraceRepository:
    return PostgresReasoningTraceRepository(session)


def get_subagent_activity_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresSubagentActivityRepository:
    return PostgresSubagentActivityRepository(session)


def get_compaction_event_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresCompactionEventRepository:
    return PostgresCompactionEventRepository(session)


def get_skill_pack_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresSkillPackRepository:
    return PostgresSkillPackRepository(session)


def get_skill_invocation_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresSkillInvocationRepository:
    return PostgresSkillInvocationRepository(session)


def get_hook_event_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresHookEventRepository:
    return PostgresHookEventRepository(session)


def get_constitution_repository(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresConstitutionRepository:
    return PostgresConstitutionRepository(session)


async def get_reasoning_service(
    trace_repository: PostgresReasoningTraceRepository = Depends(get_reasoning_trace_repository),
    compaction_repository: PostgresCompactionEventRepository = Depends(
        get_compaction_event_repository
    ),
    llm_client: LlmClient = Depends(get_llm_client),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
) -> ReasoningService:
    """The reasoning service, with the gateway client wired so a
    compaction can ask the cheap tier to summarise — the deterministic
    structural summary is used when no client is configured.

    Wired like the vision second reader and the verbalisers: the gateway
    client metered into the request ledger (flushed by the route) and
    guarded (kill-switch + injection/PII screening) like every other LLM
    entry point — a compaction's summarise call passes through the same
    choke point as the graph nodes, never around it."""
    halted = await kill_switch.is_active()
    return ReasoningService(
        trace_repository=trace_repository,
        compaction_repository=compaction_repository,
        llm_client=GuardedLlmClient(
            MeteredLlmClient(llm_client, usage_ledger, halted=halted),
            halted=halted,
        ),
    )


async def get_subagent_service(
    llm_client: LlmClient = Depends(get_llm_client),
    activity_repository: PostgresSubagentActivityRepository = Depends(
        get_subagent_activity_repository
    ),
    trace_repository: PostgresReasoningTraceRepository = Depends(get_reasoning_trace_repository),
    valid_aliases: frozenset[str] = Depends(get_valid_model_aliases),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
) -> SubagentService:
    """The subagent service, wired like the vision second reader: the
    gateway client metered into the request ledger (flushed by the route)
    and guarded (kill-switch + injection/PII screening) like every other
    LLM entry point — a subagent's call, and a finding challenge's, pass
    through the same choke point as the graph nodes, never around it."""
    halted = await kill_switch.is_active()
    return SubagentService(
        llm_client=GuardedLlmClient(
            MeteredLlmClient(llm_client, usage_ledger, halted=halted),
            halted=halted,
        ),
        activity_repository=activity_repository,
        trace_repository=trace_repository,
        valid_aliases=valid_aliases,
    )


async def get_vision_service(
    llm_client: LlmClient = Depends(get_llm_client),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
    settings: Settings = Depends(get_settings),
    valid_aliases: frozenset[str] = Depends(get_valid_model_aliases),
) -> VisionSecondReadService:
    """The vision second reader, wired like the eval-run service: the gateway
    client metered into the request ledger (flushed by the route) and guarded
    (kill-switch + injection/PII screening) like every other LLM entry point.
    Disabled by default (``AGENT_VISION_ENABLED``) — the service itself fails
    closed with a 503, it never fabricates a reading."""
    halted = await kill_switch.is_active()
    guarded = GuardedLlmClient(
        MeteredLlmClient(llm_client, usage_ledger, halted=halted),
        halted=halted,
    )
    return VisionSecondReadService(
        llm_client=guarded,
        enabled=settings.vision_enabled,
        valid_aliases=valid_aliases,
    )


async def get_verbalisation_service(
    llm_client: LlmClient = Depends(get_llm_client),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
    prices_per_million: dict[str, tuple[float, float]] = Depends(get_model_prices),
) -> VerbaliseAnomalyExplanationService:
    """The anomaly-explanation verbaliser, wired like the vision second
    reader: the gateway client metered into the request ledger (flushed by
    the route) and guarded (kill-switch + injection/PII screening) like
    every other LLM entry point. No per-service enable flag — the
    per-engagement toggle lives in apps/api, which is the only caller, and
    the route refuses while the kill-switch is engaged."""
    halted = await kill_switch.is_active()
    return VerbaliseAnomalyExplanationService(
        llm_client=GuardedLlmClient(
            MeteredLlmClient(llm_client, usage_ledger, halted=halted),
            halted=halted,
        ),
        prices_per_million=prices_per_million,
    )


def get_skill_pack_service(
    repository: PostgresSkillPackRepository = Depends(get_skill_pack_repository),
    invocation_repository: PostgresSkillInvocationRepository = Depends(
        get_skill_invocation_repository
    ),
) -> SkillPackService:
    return SkillPackService(repository=repository, invocation_repository=invocation_repository)


def get_hook_runner(
    repository: PostgresHookEventRepository = Depends(get_hook_event_repository),
) -> HookRunner:
    return HookRunner(repository=repository)


def get_constitution_service(
    repository: PostgresConstitutionRepository = Depends(get_constitution_repository),
) -> ConstitutionService:
    return ConstitutionService(repository=repository)


async def get_orchestration_service(
    run_repository: PostgresRunRepository = Depends(get_run_repository),
    hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
    llm_client: LlmClient = Depends(get_llm_client),
    api_client: RagApiClient = Depends(get_api_client),
    prompt_service: PromptService = Depends(get_prompt_service),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
    step_repository: PostgresStepRepository = Depends(get_step_repository),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ai_config_repository: PostgresAiConfigRepository = Depends(get_ai_config_repository),
    usage_service: UsageService = Depends(get_usage_service),
    prices_per_million: dict[str, tuple[float, float]] = Depends(get_model_prices),
    audit_trail_client: AuditTrailClient = Depends(get_audit_trail_client),
    constitution_service: ConstitutionService = Depends(get_constitution_service),
    hook_runner: HookRunner = Depends(get_hook_runner),
    reasoning_service: ReasoningService = Depends(get_reasoning_service),
    settings: Settings = Depends(get_settings),
) -> OrchestrationService:
    """Builds the request-scoped :class:`OrchestrationService`, sharing the process-wide
    checkpointer (``infrastructure/checkpointer.py`` — ``AsyncPostgresSaver`` after a
    successful startup, the shared in-memory fallback before startup or when Postgres
    was unreachable) so a run started in one request can be resumed from a later one —
    and, on the Postgres backend, from a later *process* after a restart. Everything
    else (the LLM client, the RAG tool client, the repositories, the graph's node
    behavior) is still freshly constructed per request, matching how ``apps/api``'s
    services are built.

    The graph's nodes resolve their system prompts through ``prompt_service`` (the versioned
    store, falling back to the hardcoded prompts when nothing is stored) — the same
    request-scoped service the ``/v1/prompts`` routes manage.

    Graph node LLM calls are metered into the request-scoped usage ledger via
    ``MeteredLlmClient`` — the recording point is the client wrapper, not
    every node (roadmap step 6). The route handler flushes that ledger to
    ``agent.llm_usage`` after the run reaches its stopping point.
    """
    # The kill-switch state is loaded once per request: the metered client
    # refuses LLM calls while halted, and the service refuses to start or
    # resume runs — two gates over the same state, so neither path can run
    # while an admin has halted agent work. The guarded wrapper is the third
    # gate, at the model-call boundary itself: every node call is injection-
    # screened and PII-redacted before the provider sees it, whatever route
    # the call came through.
    halted = await kill_switch.is_active()
    # Wave 5: the active constitution text is loaded once per request and
    # prepended to every node system prompt; the deterministic hooks gate
    # `guardrail_out` before any write; the reasoning service records the
    # summarised trace with each submitted finding and compacts long runs.
    constitution_preamble = await constitution_service.get_active_text()
    return OrchestrationService(
        llm_client=GuardedLlmClient(
            MeteredLlmClient(llm_client, usage_ledger, halted=halted), halted=halted
        ),
        api_client=api_client,
        run_repository=run_repository,
        hitl_repository=hitl_repository,
        checkpointer=get_checkpointer(),
        default_model=settings.default_model,
        max_replans=settings.max_replans,
        prompt_resolver=prompt_service,
        step_repository=step_repository,
        kill_switch=kill_switch,
        ai_config_repository=ai_config_repository,
        usage_service=usage_service,
        prices_per_million=prices_per_million,
        audit_trail_client=audit_trail_client,
        constitution_preamble=constitution_preamble,
        hook_runner=hook_runner,
        reasoning_service=reasoning_service,
    )


async def get_ray_chat_service(
    llm_client: LlmClient = Depends(get_llm_client),
    message_repository: PostgresMessageRepository = Depends(get_message_repository),
    hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
    orchestration_service: OrchestrationService = Depends(get_orchestration_service),
    ray_actions_api_client: RayActionsApiClient = Depends(get_ray_actions_api_client),
    usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
    kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ai_config_repository: PostgresAiConfigRepository = Depends(get_ai_config_repository),
    usage_service: UsageService = Depends(get_usage_service),
    prices_per_million: dict[str, tuple[float, float]] = Depends(get_model_prices),
    settings: Settings = Depends(get_settings),
) -> RayChatService:
    """Builds the request-scoped :class:`RayChatService` — reuses the same
    :func:`get_orchestration_service` an "investigate" hand-off drives, so a chat-started
    investigation shares the identical process-wide checkpointer every other run does; nothing
    about the investigation pipeline is duplicated for chat.

    The router LLM call is recorded in the request-scoped usage ledger
    (``usage_ledger``) — the same ledger the graph's node calls feed via
    ``MeteredLlmClient`` — and the route handler flushes it to
    ``agent.llm_usage`` after the turn completes.

    The router client is guarded, not raw: previously Ray's router call was the
    one LLM entry point with no kill-switch gate at the client boundary (only
    the route handler checked) and no PII redaction on the forwarded text —
    now it is screened and redacted like every node call. It is deliberately
    *not* metered as well: Ray records the router call itself in
    ``_record_usage``, and a metered wrapper would double-count it.
    """
    halted = await kill_switch.is_active()
    return RayChatService(
        llm_client=GuardedLlmClient(llm_client, halted=halted),
        message_repository=message_repository,
        hitl_repository=hitl_repository,
        orchestration_service=orchestration_service,
        default_model=settings.default_model,
        actions=build_ray_actions(ray_actions_api_client),
        usage_ledger=usage_ledger,
        ai_config_repository=ai_config_repository,
        usage_service=usage_service,
        prices_per_million=prices_per_million,
    )


def get_evaluation_service(
    run_repository: PostgresRunRepository = Depends(get_run_repository),
    hitl_repository: PostgresHitlRepository = Depends(get_hitl_repository),
) -> EvaluationService:
    return EvaluationService(run_repository=run_repository, hitl_repository=hitl_repository)


def require_experimental_features(settings: Settings = Depends(get_settings)) -> None:
    """Hides skill packs, hooks, compaction and subagent routes unless
    ``experimental_features_enabled`` is set. Answers 404 so the surface looks absent."""
    if not settings.experimental_features_enabled:
        raise HTTPException(status_code=404, detail="Not found")
