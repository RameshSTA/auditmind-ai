"""Framework-free domain entities for run and human-review persistence.

These are frozen dataclasses (the same immutable-entity convention ``apps/api``'s contexts use for
``Finding`` / ``Anomaly`` / ``Document``) mapping one-to-one onto the ``agent.runs`` and
``agent.hitl_interrupts`` tables. Durable LangGraph checkpoints have no entity here on purpose:
they live in the separate ``agent_checkpoints`` schema as the checkpointer's own tables, written
and read exclusively by ``AsyncPostgresSaver`` (``infrastructure/checkpointer.py``), never
constructed or interpreted by this service's application code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_orchestrator.domain.agents import (
    AgentRole,
    HitlDecision,
    MessageRole,
    MessageType,
    PromptVersionStatus,
    RunStatus,
)


@dataclass(frozen=True)
class AgentRun:
    """One LangGraph invocation (``agent.runs``).

    ``use_case`` names the task shape (e.g. ``"control_test"``, ``"fraud_triage"``) the planner
    decomposes. ``status`` tracks the run through the lifecycle in
    :class:`~agent_orchestrator.domain.agents.RunStatus`.
    """

    id: str
    engagement_id: str
    use_case: str
    status: RunStatus
    initiated_by: str
    task: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class HitlInterrupt:
    """One human checkpoint on a run (``agent.hitl_interrupts``).

    Created ``pending`` (``decision`` is ``None``) when the graph pauses at the interrupt node, then
    resolved when a reviewer approves/rejects/edits — the reviewer id and reason are recorded at
    that point, mirroring exactly how ``apps/api``'s reporting context records ``reviewed_by`` and
    ``disposition_reason`` on a finding. ``decision is None`` distinguishes an open interrupt from a
    resolved one without a separate status column.

    ``engagement_id`` is carried on the entity (not only the table) because it is load-bearing for
    RLS: the interrupt row must be scoped to the run's engagement, and the orchestrator that opens
    the interrupt is the one that knows it. Keeping it on the entity avoids a fragile
    persistence-only side channel and makes the isolation requirement explicit in the type.
    """

    id: str
    run_id: str
    engagement_id: str
    step_name: str
    decision: HitlDecision | None = None
    reviewer_id: str | None = None
    reason: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None


@dataclass(frozen=True)
class PromptVersion:
    """One versioned system prompt for one agent role (``agent.prompt_versions``).

    Prompt versions are global-by-role — they carry no ``engagement_id`` (see the migration's
    tenancy note): a role's active prompt is the same governance-controlled wording for every
    engagement, and access is gated at the API layer by JWT role (Auditor/ComplianceManager for
    writes), not by engagement membership. ``id`` is ``"default-<role>"`` only for the in-memory
    fallback version :meth:`PromptService.get_active` returns when nothing is stored yet — that
    sentinel is never a database row and cannot be promoted.
    """

    id: str
    role: AgentRole
    version: int
    content: str
    model_alias: str
    status: PromptVersionStatus
    created_by: str | None = None
    created_at: datetime | None = None
    promoted_at: datetime | None = None


@dataclass(frozen=True)
class LlmModelVersion:
    """One pinned model version (``agent.llm_model_versions``) — the MLflow-style registry row.

    ``alias`` is the app alias production callers load (``audit-primary``); ``vendor_model_id``
    is the pinned provider model id (``anthropic/claude-sonnet-5-5``) — the same string the
    gateway config's deployment uses. ``alias_role`` is ``champion`` (serves the alias's
    traffic) or ``challenger`` (shadow at 0% share, canary at 5%, …). ``status`` is
    ``dev`` | ``staging`` | ``prod`` | ``archived``; only a ``prod`` champion serves traffic.
    ``eval_scores`` is the promotion gate's measured JSONB (citation precision/recall,
    abstention rate, cost/task, latency p50/p95) and ``eval_run_id`` the run that measured
    them; ``approver`` is the human who approved the promotion. ``rollback_target_id`` is
    the version a rollback promotes — the previous champion, recorded at promote time, so
    rollback is one alias update. ``index_pricing`` is INDEX data (secondary aggregators),
    never a verified vendor price — see its ``pricing_source`` label.
    """

    id: str
    alias: str
    vendor_model_id: str
    provider: str
    status: str = "dev"
    alias_role: str = "challenger"
    traffic_share: int = 0
    prompt_version_id: str | None = None
    eval_scores: dict[str, Any] | None = None
    eval_run_id: str | None = None
    approver: str | None = None
    deployed_at: datetime | None = None
    rollback_target_id: str | None = None
    residency: str = "global"
    index_pricing: dict[str, Any] | None = None
    pricing_source: str | None = None
    notes: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class EvalRun:
    """One persisted retrieval-eval run over supplied answer/passage cases
    (``agent.eval_runs``).

    ``aggregate`` is the run-level summary JSONB: mean citation coverage, total unknown-citation
    count, whether the LLM judge ran (``judge_available``), and the per-case results — the same
    shape ``interface/schemas.py``'s ``EvalRunResponse`` renders. ``status`` is ``"completed"``
    for every run this service records: cases are evaluated synchronously in the request, so a
    run is never left half-finished; a failure evaluating raises instead of persisting a partial
    run.
    """

    id: str
    engagement_id: str
    status: str
    case_count: int
    pass_count: int
    aggregate: dict[str, Any]
    created_by: str | None = None
    created_at: datetime | None = None
    # The LiteLLM alias the run measured (``audit-primary``, a challenger under test, ...).
    # None for runs recorded before Wave 1 — those report under "unlabelled".
    model_alias: str | None = None


@dataclass(frozen=True)
class UseCaseOutcomeCounts:
    """How one ``use_case``'s runs broke down by terminal/in-flight status — one row per use case
    in :class:`EvaluationMetrics`'s breakdown, the same "group by the field that actually varies"
    shape a per-severity breakdown already uses elsewhere in this platform."""

    use_case: str
    status_counts: dict[str, int]


@dataclass(frozen=True)
class ApprovalRateEstimate:
    """A non-parametric bootstrap 95% confidence interval on the HITL approval rate
    (``application/bootstrap_ci.py``) — the in-app counterpart to
    ``analytics/notebooks/hitl_agreement_analysis.ipynb``'s methodology. A wide interval at small
    sample sizes is the statistically correct output, not a bug to hide."""

    point_estimate: float
    ci_low: float
    ci_high: float
    sample_size: int


@dataclass(frozen=True)
class EvaluationMetrics:
    """Real, already-recorded agent-run and HITL-decision analytics for one engagement — not a
    golden-dataset grading framework (there is no labeled answer key to grade against yet).
    Every field here is a straight aggregation over ``agent.runs`` and ``agent.hitl_interrupts``
    rows this service already writes in the normal course of starting runs and resolving HITL
    gates (``application/orchestrator.py``); nothing here is computed from a fabricated or assumed
    ground truth.
    """

    total_runs: int
    run_status_counts: dict[str, int]
    use_case_breakdown: tuple[UseCaseOutcomeCounts, ...]
    total_interrupts: int
    open_interrupts: int
    resolved_interrupts: int
    decision_counts: dict[str, int]
    recent_reject_edit_reasons: tuple[HitlInterrupt, ...]
    # None when there are zero resolved interrupts — nothing to estimate a rate over yet.
    approval_rate: ApprovalRateEstimate | None = None


@dataclass(frozen=True)
class ModelResponse:
    """The result of one gateway model call (the :class:`LlmClient` port's return type).

    Deliberately minimal: the generated ``text`` plus the ``model`` alias that produced it (for the
    checkpointed audit trail — which model saw which context) and coarse token counts for the
    per-run cost accounting the gateway centralizes. It is *not* the raw provider response object —
    keeping the port's return type provider-agnostic is the whole point of routing through a
    gateway: a node reasons over ``ModelResponse``, never over a provider-specific payload.

    ``model`` is the alias that *actually produced* the answer. When the Router's fallback
    chain served the call, that differs from the alias asked for: ``fallback_used`` is True,
    ``requested_model`` names the alias asked for, and ``model`` names the alias that answered
    — so cost accounting prices the model that ran, and the fallback is visible in the usage
    ledger, provenance and UI rather than silently hidden. With no fallback all three agree
    (``requested_model`` defaults to ``model`` when unset).
    """

    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    requested_model: str | None = None
    fallback_used: bool = False

    def __post_init__(self) -> None:
        if self.requested_model is None:
            object.__setattr__(self, "requested_model", self.model)


@dataclass
class PromptMessage:
    """One message in a gateway request (system / user / assistant).

    A plain role+content pair rather than a provider- or LangChain-specific message class, for the
    same provider-agnostic reason as :class:`ModelResponse`. The gateway adapter translates a list
    of these into whatever wire format LiteLLM expects.
    """

    role: str
    content: str


@dataclass(frozen=True)
class AiConfig:
    """One engagement's AI settings (``agent.ai_configs``) — the user-facing
    choice surface for the AI tools (Wave 2, item 6).

    ``model_primary`` is the alias agent nodes route to (``"audit-primary"`` — Claude Sonnet
    5.5 since Wave 1); ``model_fast`` is the alias for lightweight, high-volume calls (the Ray
    router) (``"audit-cheap"`` — Haiku 5.5 / GPT-6 Luna since Wave 1). ``top_k`` is
    the retrieval depth every hybrid search in the engagement uses.
    ``guardrail_strictness`` is ``"standard"`` (block on injection, redact
    PII) or ``"strict"`` (block on injection *and* on any detected PII).
    ``temperature`` is the sampling temperature for every model call in the
    engagement (0.0 = deterministic, the audit-safe default).
    ``daily_budget_usd`` is the trailing-24h spend limit that *blocks* new
    runs/chat turns once exceeded (``None`` = no limit); cost is priced from
    the gateway config, and an unpriced model means the spend is unknown, so
    the limit cannot block on unknown cost — it allows and logs.
    ``eval_pending`` is true from the moment any setting changes until the
    next standing-eval run completes (``last_eval_run_id``), so the UI can
    show that the published numbers predate the current settings.

    Per-task models (Wave 1): ``model_rag`` / ``model_orchestration`` /
    ``model_classification`` / ``model_adjudication`` / ``model_report`` are nullable
    registry aliases — ``None`` means "the task's default" (see
    :meth:`resolve_task_model`), so an engagement that never chose a per-task model runs
    exactly as before. ``data_residency`` is ``"standard"`` (global routing) or
    ``"au-only"`` (the gateway must serve only ``au`` deployments; a fallback across the
    residency boundary is refused, never silently taken).
    """

    engagement_id: str
    model_primary: str = "audit-primary"
    model_fast: str = "audit-cheap"
    top_k: int = 5
    guardrail_strictness: str = "standard"
    temperature: float = 0.0
    daily_budget_usd: float | None = None
    eval_pending: bool = False
    last_eval_run_id: str | None = None
    model_rag: str | None = None
    model_orchestration: str | None = None
    model_classification: str | None = None
    model_adjudication: str | None = None
    model_report: str | None = None
    data_residency: str = "standard"
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def resolve_task_model(self, task: str) -> str:
        """The registry alias a task runs under: the engagement's per-task choice when set,
        else the task's default (``model_primary`` for rag/orchestration/report,
        ``model_fast`` for classification, ``audit-escalation`` for adjudication — the
        escalation alias is the adjudicator because adjudication is where a second, stronger
        model earns its keep)."""
        chosen = {
            "rag": self.model_rag,
            "orchestration": self.model_orchestration,
            "classification": self.model_classification,
            "adjudication": self.model_adjudication,
            "report": self.model_report,
        }.get(task)
        if chosen:
            return chosen
        if task in ("rag", "orchestration", "report"):
            return self.model_primary
        if task == "classification":
            return self.model_fast
        if task == "adjudication":
            return "audit-escalation"
        raise ValueError(f"unknown AI task {task!r}")

    @classmethod
    def defaults(cls, engagement_id: str) -> AiConfig:
        """The safe defaults for an engagement with no stored row — what the
        API returns and what runs use until the user changes a setting."""
        return cls(engagement_id=engagement_id)


@dataclass(frozen=True)
class RetrievedChunk:
    """One evidence passage returned by apps/api's fused hybrid search — the unit real RAG
    grounds an agent's draft in (the ``hybrid_search`` tool,
    ``application/tool_registry.py``).

    ``chunk_id``/``document_id`` are real primary keys in apps/api's ``ingestion`` schema — a
    citation built from one of these is checkable against an actual row (``GET
    .../documents/{document_id}/chunks``), not a model-invented reference. This is the entity that
    closes the named RAG gap: nodes previously had no evidence-shaped value to put in a prompt at
    all.

    ``rank`` is the fused RRF score (a float, roughly ``0–0.033`` for the default ``k=60``) —
    not a 1-based position, and not an integer: the old ``int`` annotation was wrong for every
    leg (keyword ``ts_rank_cd`` and cosine similarity are floats too). ``keyword_rank`` /
    ``semantic_rank`` are the chunk's 1-based positions in each fused leg (``None`` when the
    chunk was absent from that leg); ``fused_score`` repeats ``rank`` for callers that want
    the name the API itself returns.
    """

    chunk_id: str
    document_id: str
    text: str
    rank: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    fused_score: float | None = None


@dataclass(frozen=True)
class Message:
    """One turn in a user's private Ray conversation for one engagement (``agent.messages``).

    Private per ``(engagement_id, user_id)`` — a working session with the assistant, not a
    team-shared record the way a finding or a report is. ``run_id`` is set only when
    ``message_type is MessageType.RUN_REFERENCE``: this turn handed off to the real investigation
    graph (``OrchestrationService.start_run``), and the referenced run carries its own
    plan/evidence/HITL state exactly as it does when started from the task-form UI — nothing about
    that pipeline is duplicated here, this is only a pointer at it.
    """

    id: str
    engagement_id: str
    user_id: str
    role: MessageRole
    message_type: MessageType
    content: str
    run_id: str | None = None
    metadata: dict[str, Any] | None = None
    created_at: datetime | None = None


@dataclass
class ToolPermission:
    """One entry in the tool registry: a tool and the agents allowed to call it.

    The registry enforces least-privilege by construction — a call from any agent not in
    ``allowed_agents`` is rejected before it reaches the backing API. Modelled here as data so the
    registry is a reviewable table (``application/tool_registry.py``), not scattered per-call-site
    checks.
    """

    tool_name: str
    allowed_agents: frozenset[str] = field(default_factory=frozenset)
    write: bool = False


@dataclass(frozen=True)
class RunStep:
    """One executed graph node inside a run (``agent.run_steps``) — the
    durable step trace the UI renders.

    ``duration_ms`` is the wall time between this node's completion and the
    previous node's completion as observed by the stream (the first step's
    is measured from the drive start) — the time the graph spent reaching
    that node, not a per-node profiler measurement. ``output_keys`` names the
    state keys the node wrote, never their values: node outputs can carry
    evidence text, so values stay in the checkpoint, not in this table.
    """

    id: str
    run_id: str
    engagement_id: str
    sequence: int
    node_name: str
    status: str  # "succeeded" | "failed" | "halted" (kill-switch stop)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    output_keys: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class KillSwitchEvent:
    """One kill-switch change (``agent.kill_switch_events``), append-only.

    The table is the audit trail: every engage/disengage records who did it
    and why. The current state is the latest row; no row means disengaged.
    """

    id: str
    active: bool
    actor_id: str
    reason: str
    created_at: datetime | None = None
