"""SQLAlchemy ORM models for the ``agent`` Postgres schema.

The only module in this service allowed to know about SQLAlchemy — the same "persistence model is
not a domain entity" separation ``apps/api`` establishes. Four tables: ``agent.runs``,
``agent.hitl_interrupts``, ``agent.prompt_versions``, and ``agent.eval_runs``.

Durable LangGraph checkpoints deliberately have **no model here**: they live in the separate
``agent_checkpoints`` schema as the checkpointer's own tables (``checkpoints``,
``checkpoint_blobs``, ``checkpoint_writes``, ``checkpoint_migrations``), created and owned by
``AsyncPostgresSaver.setup()`` — see ``infrastructure/checkpointer.py``. An earlier
``agent.checkpoints`` table (migration ``e1f2a3b4c5d6``) was dead schema the checkpointer never
wrote to — its columns never matched the checkpointer's own tables — and was dropped by
migration ``d3a70004de04``; do not re-add an ORM model for it.

**Columns referencing ``identity.*`` carry no ORM-level ``ForeignKey``, only a plain UUID column.**
The *database* constraint still exists — this service's own migration declares a real
``sa.ForeignKey(...)`` in its raw DDL (``migrations/versions/e1f2a3b4c5d6_...py``), enforced by
Postgres regardless of what the ORM knows. But this service's ``Base``/metadata (``orm_base.py``)
is deliberately its own, separate from ``apps/api``'s — the two are separate deployables that never
share a Python package — so it has no ``identity.users``/``identity.engagements`` ``Table`` object
registered on it at all. SQLAlchemy's unit-of-work needs every ``ForeignKey`` target actually
resolvable within the *same* ``MetaData`` to compute flush-order dependencies, so an ORM-level FK
string pointing at a table this metadata has never heard of raises `NoReferencedTableError` the
first time the ORM tries to insert a row — confirmed by hitting exactly that error against the real
stack before this comment was written. Cross-schema FKs at the DDL/migration layer (which never
need a `Table` object, only a string for `CREATE TABLE ... REFERENCES`) are unaffected and still
declared there — see that migration's own comment for the ``apps/api`` convention this still
follows at the SQL level, just not at the ORM level across a service boundary.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agent_orchestrator.infrastructure.orm_base import Base


class AgentRunModel(Base):
    """``agent.runs`` — one row per LangGraph invocation."""

    __tablename__ = "runs"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    use_case: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    initiated_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    task: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class HitlInterruptModel(Base):
    """``agent.hitl_interrupts`` — one row per human checkpoint.

    Created ``pending`` (``decision`` NULL) when the graph pauses; resolved when a reviewer
    dispositions it. ``decision IS NULL`` distinguishes an open interrupt from a resolved one, the
    same append-then-resolve shape ``apps/api``'s reporting context uses for finding disposition —
    both the AI draft and the human decision stay durable.
    """

    __tablename__ = "hitl_interrupts"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent.runs.id"), nullable=False, index=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    step_name: Mapped[str] = mapped_column(String, nullable=False)
    decision: Mapped[str | None] = mapped_column(String, nullable=True)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MessageModel(Base):
    """``agent.messages`` — one turn in a user's private Ray conversation for one
    engagement (the chat interface's persistence). Never updated once written; a conversation only
    grows."""

    __tablename__ = "messages"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String, nullable=False)
    message_type: Mapped[str] = mapped_column(String, nullable=False, default="text")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent.runs.id"), nullable=True
    )
    # Python attribute named `extra`, not `metadata` — `Base.metadata` is SQLAlchemy Declarative's
    # own reserved attribute (the MetaData object), so a column attribute of that name would shadow
    # it. The DB column itself is still named `metadata`, via the explicit column-name argument.
    extra: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PromptVersionModel(Base):
    """``agent.prompt_versions`` — one versioned system prompt per agent role.

    Global-by-role (no ``engagement_id``): a role's active prompt governs every engagement, so
    the engagement-membership RLS pattern the other ``agent.*`` tables use cannot apply — see
    the migration's tenancy note. The one-active-version-per-role invariant is the partial
    unique index below (``status = 'active'``) plus ``PromptService.promote`` archiving the
    previously active version first.
    """

    __tablename__ = "prompt_versions"
    __table_args__ = (
        Index(
            "uq_agent_prompt_versions_one_active_per_role",
            "role",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        {"schema": "agent"},
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    role: Mapped[str] = mapped_column(String, nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    model_alias: Mapped[str] = mapped_column(String, nullable=False, default="audit-primary")
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmModelVersionModel(Base):
    """``agent.llm_model_versions`` — one pinned model version in the governed registry.

    Global (no ``engagement_id``): a version governs every engagement, so the
    engagement-membership RLS pattern the other ``agent.*`` tables use cannot apply — see the
    migration's tenancy note. The one-production-champion-per-alias invariant is the partial
    unique index in the migration plus ``ModelRegistryService.promote`` demoting the previous
    champion first.
    """

    __tablename__ = "llm_model_versions"
    __table_args__ = (
        Index(
            "uq_llm_model_versions_one_prod_champion",
            "alias",
            unique=True,
            postgresql_where=text("alias_role = 'champion' AND status = 'prod'"),
        ),
        {"schema": "agent"},
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    alias: Mapped[str] = mapped_column(String, nullable=False, index=True)
    vendor_model_id: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="dev")
    alias_role: Mapped[str] = mapped_column(String, nullable=False, default="challenger")
    traffic_share: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    eval_scores: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    eval_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    approver: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rollback_target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    residency: Mapped[str] = mapped_column(String, nullable=False, default="global")
    index_pricing: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    pricing_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class EvalRunModel(Base):
    """``agent.eval_runs`` — one persisted retrieval-eval run for one engagement.

    Append-only (no UPDATE grant in the migration): a run is created complete, never edited.
    ``aggregate`` is the run-level summary JSONB — mean citation coverage, total unknown
    citations, ``judge_available``, and the per-case results. Engagement-scoped exactly like
    ``agent.runs`` (same RLS membership policy).
    """

    __tablename__ = "eval_runs"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="completed")
    case_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pass_count: Mapped[int] = mapped_column(Integer, nullable=False)
    aggregate: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model_alias: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LlmUsageModel(Base):
    """``agent.llm_usage`` — one persisted row per completed LLM call (Phase 0,
    roadmap step 6).

    Append-only (SELECT + INSERT grant only, migration ``d3a70005de05``): a
    usage row is a measurement, never edited. ``cost_usd`` is NULL when no
    caller-supplied price existed for the model — NULL means "unpriced", never
    "free". Engagement-scoped by the standard membership RLS policy.
    """

    __tablename__ = "llm_usage"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    model_alias: Mapped[str] = mapped_column(String, nullable=False, index=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    fallback_used: Mapped[bool] = mapped_column(nullable=False, default=False)
    fallback_model: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RunStepModel(Base):
    """``agent.run_steps`` — one row per executed graph node, the durable
    step trace. ``output_keys`` names the state keys the node wrote, never
    their values (values stay in the LangGraph checkpoint)."""

    __tablename__ = "run_steps"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    node_name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="succeeded")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_keys: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KillSwitchEventModel(Base):
    """``agent.kill_switch_events`` — append-only kill-switch history. The
    current state is the latest row; no row means disengaged. Global, not
    engagement-scoped: halting agent work is a deployment-wide operator act."""

    __tablename__ = "kill_switch_events"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    active: Mapped[bool] = mapped_column(nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReasoningTraceModel(Base):
    """``agent.reasoning_traces`` — one summarised reasoning trace per
    investigation step. Append-only (SELECT + INSERT grant only, see the
    Wave 5 migration): a trace records reasoning that happened, never
    edited. Engagement-scoped by the standard membership RLS policy.

    ``considered`` / ``ruled_out`` are JSONB: the structured summary —
    never raw chain-of-thought (there is no column that could hold it).
    """

    __tablename__ = "reasoning_traces"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    finding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    step_name: Mapped[str] = mapped_column(String, nullable=False)
    effort: Mapped[str] = mapped_column(String, nullable=False)
    model_alias: Mapped[str] = mapped_column(String, nullable=False)
    considered: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    ruled_out: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    what_would_change: Mapped[str] = mapped_column(Text, nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    thinking_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    abstained: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SubagentActivityModel(Base):
    """``agent.subagent_activities`` — one specialist subagent run. The
    stored ``summary`` is what the subagent returned to the
    orchestrator, never its transcript. Append-only, engagement-scoped
    like ``agent.reasoning_traces``."""

    __tablename__ = "subagent_activities"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    finding_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    role: Mapped[str] = mapped_column(String, nullable=False)
    model_alias: Mapped[str] = mapped_column(String, nullable=False)
    task: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    verdict: Mapped[str] = mapped_column(String, nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    challenge_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CompactionEventModel(Base):
    """``agent.compaction_events`` — one summarise-and-continue event.
    Append-only, engagement-scoped like ``agent.reasoning_traces``."""

    __tablename__ = "compaction_events"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    steps_compacted: Mapped[int] = mapped_column(Integer, nullable=False)
    tokens_before: Mapped[int] = mapped_column(Integer, nullable=False)
    tokens_after: Mapped[int] = mapped_column(Integer, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SkillPackModel(Base):
    """``agent.skill_packs`` — one versioned procedure pack. Global by
    name (no ``engagement_id``): a pack's active version governs every
    engagement, so the engagement-membership RLS pattern cannot apply —
    see the migration's tenancy note. The one-active-version-per-name
    invariant is the partial unique index below plus
    ``SkillPackService.promote`` archiving the previously active
    version first."""

    __tablename__ = "skill_packs"
    __table_args__ = (
        Index(
            "uq_agent_skill_packs_one_active_per_name",
            "name",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        {"schema": "agent"},
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String, nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    expected_evidence: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SkillInvocationModel(Base):
    """``agent.skill_invocations`` — one invocation of a skill pack
    inside a run. Append-only, engagement-scoped like
    ``agent.reasoning_traces``."""

    __tablename__ = "skill_invocations"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    skill_name: Mapped[str] = mapped_column(String, nullable=False)
    skill_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="invoked")
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class HookEventModel(Base):
    """``agent.hook_events`` — one deterministic hook outcome, pass or
    block. Append-only, engagement-scoped like
    ``agent.reasoning_traces``."""

    __tablename__ = "hook_events"
    __table_args__ = {"schema": "agent"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    hook: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    passed: Mapped[bool] = mapped_column(nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ConstitutionVersionModel(Base):
    """``agent.constitution_versions`` — one version of the Audit
    Constitution. Global (no ``engagement_id``): one constitution
    governs every engagement, so the engagement-membership RLS pattern
    cannot apply — see the migration's tenancy note. The
    one-active-version invariant is the partial unique index below
    plus ``ConstitutionService.promote`` archiving the previously
    active version first."""

    __tablename__ = "constitution_versions"
    __table_args__ = (
        Index(
            "uq_agent_constitution_one_active",
            "status",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        {"schema": "agent"},
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    principles: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AiConfigModel(Base):
    """``agent.ai_configs`` — one row per engagement holding the user's AI
    settings (model choice, retrieval depth, guardrail strictness,
    temperature, daily spend limit). No row means the engagement runs on the
    safe defaults (``AiConfig.defaults``) — reads never fail for want of a
    row. Engagement-scoped exactly like ``agent.runs`` (same RLS membership
    policy in the migration). ``eval_pending`` is true from a settings change
    until the next standing-eval run completes; ``last_eval_run_id`` is that
    run, so the UI can show the numbers predate the current settings until
    the re-run lands."""

    __tablename__ = "ai_configs"
    __table_args__ = {"schema": "agent"}

    engagement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    model_primary: Mapped[str] = mapped_column(String, nullable=False, default="audit-primary")
    model_fast: Mapped[str] = mapped_column(String, nullable=False, default="audit-cheap")
    top_k: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    guardrail_strictness: Mapped[str] = mapped_column(String, nullable=False, default="standard")
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    daily_budget_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    eval_pending: Mapped[bool] = mapped_column(nullable=False, default=False)
    last_eval_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Per-task model aliases (Wave 1) — nullable: NULL means "the task's default"
    # (see AiConfig.resolve_task_model). ``data_residency`` is 'standard' or 'au-only'.
    model_rag: Mapped[str | None] = mapped_column(String, nullable=True)
    model_orchestration: Mapped[str | None] = mapped_column(String, nullable=True)
    model_classification: Mapped[str | None] = mapped_column(String, nullable=True)
    model_adjudication: Mapped[str | None] = mapped_column(String, nullable=True)
    model_report: Mapped[str | None] = mapped_column(String, nullable=True)
    data_residency: Mapped[str] = mapped_column(String, nullable=False, default="standard")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
