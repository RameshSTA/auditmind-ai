"""Adapter ports for the Agent Orchestration context.

The two things every LLM-calling node depends on — a way to call a model, and a way to persist a
run — are protocols here, not concrete classes, for the same reason the rest of this codebase uses
ports everywhere (see ``apps/api``'s ``retrieval`` context injecting ``EmbeddingGenerator`` around
BGE-M3): the application layer and the graph nodes stay testable against fakes, and the real
LiteLLM-gateway / real-Postgres adapters are a swap behind the port, not a redesign.

:class:`LlmClient` is the single most important port in the service. Every agent node that reasons
with a model calls ``LlmClient.complete`` — never LiteLLM, never a provider SDK directly. This is
what makes the whole graph runnable and testable with a fake client today, before any API key
exists, and makes swapping the underlying model a gateway-config change rather than a code change.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from agent_orchestrator.domain.agents import (
    AgentRole,
    HitlDecision,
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
    ModelResponse,
    PromptMessage,
    PromptVersion,
    RetrievedChunk,
    RunStep,
)
from agent_orchestrator.domain.reasoning import (
    CompactionEvent,
    ConstitutionVersion,
    HookEvent,
    ReasoningTrace,
    SkillInvocation,
    SkillPack,
    SubagentActivity,
)
from agent_orchestrator.domain.usage import LlmUsageRecord, UsageLedger


class LlmClient(Protocol):
    """The model-access port — the only thing an agent node calls to reason with a model.

    A single method: turn a list of messages into a :class:`ModelResponse`. ``model`` is a LiteLLM
    model *alias* (a name from ``config/litellm.yaml``'s ``model_list``), not a raw provider model
    id — routing that alias to a concrete model, applying rate limits and cost tracking, and
    supplying the provider credential are all the gateway's job, invisible to the caller.

    The real adapter (``infrastructure/llm_client.py``) raises ``LlmProviderNotConfiguredError`` if
    no ``AGENT_LLM_API_KEY`` is present; a fake adapter (used in every test) returns a canned
    ``ModelResponse`` with no network call. A node written against this port behaves identically
    against either — that is the entire point.

    ``image_base64`` (Wave 8) attaches one page image to the last user message as an OpenAI-style
    ``image_url`` content block, for vision-model calls only. ``None`` (the default) means a
    text-only call — every existing caller is unaffected. The image is never logged and never
    stored by the adapter; it travels only to the provider the alias routes to.
    """

    async def complete(
        self,
        *,
        messages: list[PromptMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        residency: str | None = None,
        image_base64: str | None = None,
        image_mime_type: str = "image/png",
    ) -> ModelResponse: ...


class RunRepository(Protocol):
    """Persistence for ``agent.runs`` — create a run, advance its status, read it back.

    Owned by this context (the ``agent`` schema is this service's), so its concrete adapter writes
    through SQLAlchemy the same way ``apps/api``'s owned-table repositories do. All access is
    engagement-scoped by the RLS policy on ``agent.runs`` — this port never adds a ``WHERE
    engagement_id`` clause of its own, the database enforces it.
    """

    async def create_run(self, run: AgentRun) -> AgentRun: ...

    async def get_run(self, run_id: str) -> AgentRun | None: ...

    async def set_status(self, run_id: str, status: RunStatus) -> None: ...

    async def transition_status(
        self,
        run_id: str,
        *,
        from_statuses: tuple[RunStatus, ...],
        to_status: RunStatus,
    ) -> bool:
        """Atomically moves a run to ``to_status`` only when its current
        status is one of ``from_statuses`` — the race arbiter for force-kill:
        the kill path and the run finishing normally both attempt a
        transition, and exactly one wins. Returns ``True`` when this call
        made the move, ``False`` when the run was already in another status
        (finished, already killed, or never existed)."""
        ...

    async def list_runs(self, engagement_id: str) -> list[AgentRun]: ...


class StepRepository(Protocol):
    """Persistence for the per-node step trace (``agent.run_steps``)."""

    async def record_step(self, step: RunStep) -> RunStep: ...

    async def list_steps(self, run_id: str) -> list[RunStep]: ...


class KillSwitchRepository(Protocol):
    """The kill-switch state (``agent.kill_switch_events``), append-only."""

    async def is_active(self) -> bool: ...

    async def record_event(
        self, *, active: bool, actor_id: str, reason: str
    ) -> KillSwitchEvent: ...

    async def latest_event(self) -> KillSwitchEvent | None: ...


class ApiSearchClient(Protocol):
    """Real evidence retrieval against apps/api's own search endpoints — the ``hybrid_search``
    tool (``application/tool_registry.py``). A specialist node calls this, not the LLM, to gather
    real passages before it ever drafts anything — the LLM only ever sees what this returns.

    This is the *fused* hybrid search (``GET .../search/hybrid``): one call runs the keyword
    leg and the semantic leg and combines them with reciprocal rank fusion, so the agent
    always searches both ways at once instead of picking one leg and missing what the
    other would have found. The old semantic-only call was the same tool in name only —
    the registry already called it ``hybrid_search`` while the port called the semantic
    leg behind it."""

    async def hybrid_search(
        self, *, engagement_id: str, query: str, limit: int = 5
    ) -> list[RetrievedChunk]: ...

    async def get_standing_eval(self, *, engagement_id: str) -> dict[str, Any]:
        """The rule-engine standing evaluation (``GET .../risk/standing-eval``)
        — per-rule precision/recall over the labelled sample set, embedded
        verbatim in the standing eval run's aggregate."""
        ...


class FindingWriter(Protocol):
    """Writes an agent's evidence-grounded draft back into apps/api's reporting context as a real
    ``reporting.findings`` row, citing the real chunks its evidence came from (the
    ``submit_finding_draft`` tool) — the write half of the RAG loop. The finding is created as a
    draft; apps/api's existing, unmodified human sign-off gate (an Auditor or Fraud Analyst
    confirming/rejecting) is what makes it count, exactly as it is for a manually-authored
    finding.

    Takes the full :class:`RetrievedChunk` list (not bare ids) so the adapter can attach each
    citation's own snippet as ``citation_text`` — apps/api's ``AttachEvidenceRequest`` requires a
    non-empty citation, and only the chunk itself has text worth quoting there.
    """

    async def submit_finding_draft(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        evidence: list[RetrievedChunk],
        ai_model: str | None = None,
        ai_cost_usd: float | None = None,
        ai_fallback_used: bool = False,
    ) -> str: ...


class ContextReader(Protocol):
    """Read-only context lookups against apps/api's already-computed signals — the
    ``get_anomaly_cluster``/``get_risk_score`` and ``graph_traverse`` tools. Plain ``dict`` results
    (not typed entities like :class:`RetrievedChunk`): these feed a prompt as contextual grounding,
    not a citation graph an evidence chain is built from, so the extra type ceremony isn't pulling
    its weight the way it does for evidence chunks."""

    async def list_anomalies(self, *, engagement_id: str) -> list[dict[str, object]]: ...

    async def list_risk_scores(self, *, engagement_id: str) -> list[dict[str, object]]: ...

    async def list_vendors(self, *, engagement_id: str) -> list[dict[str, object]]: ...


class SqlTemplateClient(Protocol):
    """The ``run_sql_template`` tool — apps/api's parameterised-query-template
    surface (``apps/api``'s query context, Phase 3). The SQL specialist never
    authors SQL: it picks a template from the list this port returns and binds
    parameters, and this port is the only way it runs one."""

    async def list_query_templates(self, *, engagement_id: str) -> list[dict[str, object]]: ...

    async def run_sql_template(
        self, *, engagement_id: str, template_key: str, params: dict[str, object]
    ) -> dict[str, object]: ...


class AuditTrailClient(Protocol):
    """Reports an agent run's terminal outcome into apps/api's audit trail
    (``POST .../audit-events/agent-run``) — the bridge that closes the gap
    where the orchestrator's runs lived only in its own service and never
    appeared in the trail a reviewer reads. A separate face from
    :class:`RagApiClient`: this is audit reporting, not evidence tooling, and
    the orchestrator (not the graph nodes) is its only caller."""

    async def record_agent_run_completed(
        self, *, engagement_id: str, run_id: str, use_case: str, status: str
    ) -> None: ...


class RagApiClient(ApiSearchClient, FindingWriter, ContextReader, SqlTemplateClient, Protocol):
    """The combined RAG tool port :class:`~agent_orchestrator.application.nodes.AgentNodes`
    actually depends on. One adapter (``infrastructure/api_client.py``'s ``HttpApiClient``)
    implements all three faces; nodes depend on this single combined shape rather than juggling
    three separate constructor parameters for what is, in practice, always the same apps/api HTTP
    client bound to the same caller's bearer token."""


class HitlRepository(Protocol):
    """Persistence for ``agent.hitl_interrupts``.

    ``open_interrupt`` records a pending human checkpoint when the graph pauses; ``resolve``
    records the reviewer's decision. The append-then-resolve shape (rather than deleting/replacing)
    keeps every human decision durable for the audit trail, the same guarantee
    ``apps/api``'s audit_trail context already provides.
    """

    async def open_interrupt(self, interrupt: HitlInterrupt) -> HitlInterrupt: ...

    async def get_interrupt(self, interrupt_id: str) -> HitlInterrupt | None: ...

    async def resolve(
        self, interrupt_id: str, *, decision: HitlDecision, reviewer_id: str, reason: str | None
    ) -> HitlInterrupt: ...

    async def list_open_for_run(self, run_id: str) -> list[HitlInterrupt]: ...

    async def list_all_for_engagement(self, engagement_id: str) -> list[HitlInterrupt]:
        """Every interrupt for the engagement, open or resolved — what ``EvaluationMetrics``
        aggregates over (``application/evaluation.py``). Distinct from ``list_open_for_run``,
        which a reviewing UI polls for one run's *pending* decision; this is read-only analytics
        over the full, already-recorded history."""
        ...


class RayActionsApiClient(Protocol):
    """The six direct-action tool calls Ray's chat router may invoke
    (``application/ray_actions.py``) — a third, independent face of apps/api access alongside
    :class:`ApiSearchClient`/:class:`FindingWriter`/:class:`ContextReader`, since these are
    dispatched directly from a chat turn, outside the investigation graph entirely, not by a
    specialist node reasoning over a plan."""

    async def import_transactions(
        self, *, engagement_id: str, transactions: list[dict[str, object]]
    ) -> list[dict[str, object]]: ...

    async def run_risk_scan(self, *, engagement_id: str) -> list[dict[str, object]]: ...

    async def compute_risk_scores(self, *, engagement_id: str) -> list[dict[str, object]]: ...

    async def resolve_vendors(self, *, engagement_id: str) -> dict[str, object]: ...

    async def generate_report(self, *, engagement_id: str) -> dict[str, object]: ...

    async def generate_embeddings(
        self, *, engagement_id: str, document_id: str
    ) -> dict[str, object]: ...


class MessageRepository(Protocol):
    """Persistence for ``agent.messages`` — one user's private Ray thread on one engagement.

    Never updated or deleted once created (the same append-only discipline every other governance
    record in this platform follows) — a conversation only ever grows.
    """

    async def create_message(self, message: Message) -> Message: ...

    async def get_message(self, message_id: str) -> Message | None: ...

    async def list_messages(self, *, engagement_id: str, user_id: str) -> list[Message]: ...


class PromptResolver(Protocol):
    """Read-only prompt resolution — the narrow port :class:`AgentNodes` depends on, so a node
    never knows whether its system prompt came from the versioned store or the hardcoded
    fallback. The full read/write surface is :class:`PromptVersionRepository` below; the
    resolver is deliberately the one method a running graph needs."""

    async def get_active(self, role: AgentRole) -> PromptVersion | None: ...


class PromptVersionRepository(Protocol):
    """Persistence for ``agent.prompt_versions`` — the versioned system-prompt store.

    Global-by-role (no ``engagement_id``): the same wording governs every engagement, so the
    engagement-membership RLS pattern the other ``agent.*`` tables use cannot apply — see the
    migration's tenancy note. The one-active-version-per-role invariant is enforced twice: by
    the partial unique index in the migration, and by ``PromptService.promote`` archiving the
    previously active version before activating the new one.
    """

    async def create(self, version: PromptVersion) -> PromptVersion: ...

    async def get_by_id(self, version_id: str) -> PromptVersion | None: ...

    async def list_by_role(self, role: AgentRole | None) -> list[PromptVersion]: ...

    async def get_active(self, role: AgentRole) -> PromptVersion | None: ...

    async def set_status(
        self,
        version_id: str,
        *,
        status: PromptVersionStatus,
        promoted_at: datetime | None = None,
    ) -> PromptVersion | None: ...


class LlmModelRegistryRepository(Protocol):
    """Persistence for ``agent.llm_model_versions`` — the governed LLM model registry.

    Global (no ``engagement_id``): one version governs every engagement, so the
    engagement-membership RLS pattern cannot apply — see the migration's tenancy note. The
    one-production-champion-per-alias invariant is enforced twice: by the partial unique index
    in the migration, and by ``ModelRegistryService.promote`` demoting the previous champion
    before activating the new one.
    """

    async def create(self, version: LlmModelVersion) -> LlmModelVersion: ...

    async def get_by_id(self, version_id: str) -> LlmModelVersion | None: ...

    async def list_versions(
        self, *, alias: str | None = None, status: str | None = None
    ) -> list[LlmModelVersion]: ...

    async def get_champion(self, alias: str) -> LlmModelVersion | None: ...

    async def update(self, version: LlmModelVersion) -> LlmModelVersion: ...


class AiConfigRepository(Protocol):
    """Persistence for ``agent.ai_configs`` — one row per engagement, upserted
    (a missing row means the engagement runs on the safe defaults, so reads
    never fail for want of a row). Engagement-scoped like ``agent.runs``
    (same RLS membership policy in the migration)."""

    async def get_by_engagement(self, engagement_id: str) -> AiConfig | None: ...

    async def upsert(self, config: AiConfig) -> AiConfig: ...


class EvalRunRepository(Protocol):
    """Persistence for ``agent.eval_runs`` — append-only: a run is created complete, never
    updated afterwards, so there is no ``set_status`` here. Engagement-scoped like
    ``agent.runs`` (same RLS membership policy in the migration)."""

    async def create(self, run: EvalRun) -> EvalRun: ...

    async def get_by_id(self, run_id: str) -> EvalRun | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[EvalRun]: ...


class UsageLedgerRepository(Protocol):
    """Persistence for the LLM usage ledger (``agent.llm_usage``) — append-only.

    One row per completed LLM call. The in-memory :class:`UsageLedger` is the
    unit-tested definition of the aggregation math; this port is the durable
    half (roadmap step 6). Reads return a populated ledger so callers get the
    same math over persisted rows that they get over in-memory ones.
    """

    async def record_many(
        self,
        records: list[LlmUsageRecord],
        *,
        engagement_id: str,
        user_id: str,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> int: ...

    async def load_ledger(
        self, engagement_id: str, *, since: datetime | None = None
    ) -> UsageLedger: ...


class ReasoningTraceRepository(Protocol):
    """Persistence for ``agent.reasoning_traces`` — append-only: a trace
    is a record of reasoning that happened, never edited after the fact.
    Engagement-scoped like ``agent.runs`` (same RLS membership policy)."""

    async def record(self, trace: ReasoningTrace) -> ReasoningTrace: ...

    async def get_by_id(self, trace_id: str) -> ReasoningTrace | None: ...

    async def list_for_finding(self, finding_id: str) -> list[ReasoningTrace]: ...

    async def list_for_run(self, run_id: str) -> list[ReasoningTrace]: ...

    async def total_thinking_tokens_for_run(self, run_id: str) -> int: ...


class SubagentActivityRepository(Protocol):
    """Persistence for ``agent.subagent_activities`` — append-only.
    Engagement-scoped like ``agent.runs``."""

    async def record(self, activity: SubagentActivity) -> SubagentActivity: ...

    async def list_for_run(self, run_id: str) -> list[SubagentActivity]: ...

    async def list_for_engagement(self, engagement_id: str) -> list[SubagentActivity]: ...


class CompactionEventRepository(Protocol):
    """Persistence for ``agent.compaction_events`` — append-only.
    Engagement-scoped like ``agent.runs``."""

    async def record(self, event: CompactionEvent) -> CompactionEvent: ...

    async def list_for_run(self, run_id: str) -> list[CompactionEvent]: ...


class SkillPackRepository(Protocol):
    """Persistence for ``agent.skill_packs`` — the versioned procedure
    packs, following the prompt-registry pattern exactly (draft →
    promote → active, one active version per name, partial unique
    index in the migration).

    Global-by-name (no ``engagement_id``): a pack's active version
    governs every engagement, so the engagement-membership RLS pattern
    cannot apply — the API layer gates writes to Auditor /
    ComplianceManager JWT roles, the same as prompt versions."""

    async def create(self, pack: SkillPack) -> SkillPack: ...

    async def get_by_id(self, pack_id: str) -> SkillPack | None: ...

    async def list_by_name(self, name: str | None) -> list[SkillPack]: ...

    async def get_active(self, name: str) -> SkillPack | None: ...

    async def set_status(
        self,
        pack_id: str,
        *,
        status: str,
        promoted_at: datetime | None = None,
    ) -> SkillPack | None: ...


class SkillInvocationRepository(Protocol):
    """Persistence for ``agent.skill_invocations`` — append-only.
    Engagement-scoped like ``agent.runs``."""

    async def record(self, invocation: SkillInvocation) -> SkillInvocation: ...

    async def list_for_run(self, run_id: str) -> list[SkillInvocation]: ...


class HookEventRepository(Protocol):
    """Persistence for ``agent.hook_events`` — append-only: every hook
    outcome, pass or block, is a durable record. Engagement-scoped
    like ``agent.runs``."""

    async def record(self, event: HookEvent) -> HookEvent: ...

    async def list_for_engagement(self, engagement_id: str) -> list[HookEvent]: ...


class ConstitutionRepository(Protocol):
    """Persistence for ``agent.constitution_versions`` — versioned like
    prompts (draft → promote → active, one active version, partial
    unique index in the migration). Global (no ``engagement_id``):
    the API layer gates writes to Auditor / ComplianceManager JWT
    roles."""

    async def create(self, version: ConstitutionVersion) -> ConstitutionVersion: ...

    async def get_by_id(self, version_id: str) -> ConstitutionVersion | None: ...

    async def list_versions(self) -> list[ConstitutionVersion]: ...

    async def get_active(self) -> ConstitutionVersion | None: ...

    async def set_status(
        self,
        version_id: str,
        *,
        status: str,
        promoted_at: datetime | None = None,
    ) -> ConstitutionVersion | None: ...
