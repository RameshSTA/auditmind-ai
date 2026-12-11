"""The nine agent identities and the fixed set of run outcomes.

Framework-free: this module names the agents and outcomes the graph is built from, but knows
nothing about LangGraph, HTTP, or the database. The ``application`` layer maps each
:class:`AgentRole` to a concrete graph node; the ``interface`` layer maps each
:class:`RunStatus` to a response. Keeping these as enums here (not bare strings scattered across
the graph builder) is the same discipline ``apps/api`` uses for ``EngagementRole`` /
``AnomalyStatus`` — one authoritative definition, referenced everywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AgentRole(str, Enum):
    """The nine specialized agents of the master graph.

    The Planner is the orchestration root; the four evidence specialists (Retrieval, SQL,
    Knowledge Graph, Fraud Detection) fan out in parallel; Context Engineering, Evaluation, and
    Guardrail are cross-cutting stages every synthesis passes through; Report Generation runs only
    after human approval.
    """

    PLANNER = "planner"
    RETRIEVAL = "retrieval"
    SQL = "sql"
    KNOWLEDGE_GRAPH = "knowledge_graph"
    FRAUD_DETECTION = "fraud_detection"
    REPORT_GENERATION = "report_generation"
    CONTEXT_ENGINEERING = "context_engineering"
    EVALUATION = "evaluation"
    GUARDRAIL = "guardrail"
    #: The direct-action dispatcher Ray's chat router
    #: (``application/ray_chat_service.py``) invokes for a request that names one specific
    #: data operation (import transactions, run the anomaly scan, generate a report, ...) rather
    #: than needing the full plan/evidence/evaluate/guardrail investigation pipeline. Kept as its
    #: own role, not folded into an existing one, so
    #: the tool registry's least-privilege table stays an honest record of exactly which tools this
    #: dispatcher — and nothing else — may call.
    RAY_ACTIONS = "ray_actions"


#: The four evidence-gathering specialists that can run concurrently in the fan-out superstep.
#: Named once here so the graph builder and the plan validator agree on exactly which agents are
#: parallelizable, rather than each re-listing them.
EVIDENCE_SPECIALISTS: frozenset[AgentRole] = frozenset(
    {
        AgentRole.RETRIEVAL,
        AgentRole.SQL,
        AgentRole.KNOWLEDGE_GRAPH,
        AgentRole.FRAUD_DETECTION,
    }
)


class RunStatus(str, Enum):
    """Terminal and in-flight states of a single graph execution.

    ``RUNNING`` and ``AWAITING_HUMAN_REVIEW`` are the two non-terminal states; the rest are
    distinct terminal outcomes kept separate rather than collapsed into one generic "failed". A
    run that produced a report ends ``COMPLETED``; one that could not reach a confident answer
    ends ``CANNOT_CONCLUDE``; a guardrail hard stop ends ``HALTED``; an unhandled operational fault
    ends ``FAILED`` (admin-resumable from its last checkpoint); a run stopped by the kill-switch
    while mid-flight ends ``KILLED`` — its step trace up to the kill is preserved and labelled
    partial by the halted ``kill_switch`` step, never deleted.
    """

    PENDING = "pending"
    RUNNING = "running"
    AWAITING_HUMAN_REVIEW = "awaiting_human_review"
    COMPLETED = "completed"
    CANNOT_CONCLUDE = "cannot_conclude"
    HALTED = "halted"
    FAILED = "failed"
    KILLED = "killed"


class HitlDecision(str, Enum):
    """A reviewer's disposition at a human-in-the-loop interrupt.

    Mirrors the confirm/reject vocabulary ``apps/api``'s reporting context already uses for finding
    disposition — an agent run's HITL gate and a manual finding's sign-off gate are the same
    governance act, so they share the same three outcomes.
    """

    APPROVE = "approve"
    REJECT = "reject"
    EDIT = "edit"


class PromptVersionStatus(str, Enum):
    """Lifecycle of one stored prompt version (``agent.prompt_versions``).

    Exactly one version per role is ``ACTIVE`` at a time (enforced by a partial unique index in
    the migration and by ``PromptService.promote`` archiving the previously active version);
    a new version starts ``DRAFT`` and only becomes ``ACTIVE`` via promote; ``ARCHIVED`` versions
    are kept for audit/rollback and are never deleted.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class MessageRole(str, Enum):
    """Who authored one Ray chat message (``agent.messages`` — the conversational layer
    added alongside the existing task-form/run pipeline, not a replacement for it)."""

    USER = "user"
    ASSISTANT = "assistant"


class MessageType(str, Enum):
    """How a chat message's ``content`` should be read — plain prose, a direct-action tool's real
    result, or a pointer at a full investigation run (its own plan/evidence/HITL state, unchanged)
    that this message handed off to."""

    TEXT = "text"
    ACTION_RESULT = "action_result"
    RUN_REFERENCE = "run_reference"


@dataclass(frozen=True)
class RoleDefinition:
    """The explicit, API-visible definition of one agent role: what it does,
    what it may call, and whether it reasons with a model. This is the
    registry the ``GET /v1/agent-roles`` endpoint returns and the UI's
    agent-runs view renders — one authoritative spelling per role, so the
    graph, the prompt store, and the UI can never disagree about what a role
    is. ``prompt_key`` is the role value the versioned prompt store keys its
    active system prompt by (see ``application/nodes.py``)."""

    role: AgentRole
    name: str
    description: str
    calls_llm: bool
    tools: tuple[str, ...] = ()


ROLE_DEFINITIONS: tuple[RoleDefinition, ...] = (
    RoleDefinition(
        role=AgentRole.PLANNER,
        name="Planner",
        description=(
            "Orchestration root: decomposes the task into an evidence plan "
            "naming which specialists run, then routes their results."
        ),
        calls_llm=True,
        tools=("plan",),
    ),
    RoleDefinition(
        role=AgentRole.RETRIEVAL,
        name="Retrieval specialist",
        description=(
            "Evidence specialist: hybrid search (keyword + vector, RRF-fused) "
            "over the engagement's chunks, returning cited passages."
        ),
        calls_llm=True,
        tools=("hybrid_search",),
    ),
    RoleDefinition(
        role=AgentRole.SQL,
        name="SQL specialist",
        description=(
            "Evidence specialist: runs only code-defined, parameterised SQL "
            "templates against the engagement's tables — never raw SQL."
        ),
        calls_llm=True,
        tools=("run_sql_template", "list_query_templates"),
    ),
    RoleDefinition(
        role=AgentRole.KNOWLEDGE_GRAPH,
        name="Knowledge-graph specialist",
        description=(
            "Evidence specialist: queries the Neo4j vendor graph for shared "
            "entities and relationships between vendors."
        ),
        calls_llm=True,
        tools=("list_vendors",),
    ),
    RoleDefinition(
        role=AgentRole.FRAUD_DETECTION,
        name="Fraud-detection specialist",
        description=(
            "Evidence specialist: reads the engagement's anomalies and risk "
            "scores (rule engine + ML ensemble) for the task."
        ),
        calls_llm=True,
        tools=("list_anomalies", "list_risk_scores"),
    ),
    RoleDefinition(
        role=AgentRole.CONTEXT_ENGINEERING,
        name="Context engineering",
        description=(
            "Cross-cutting stage: packs the specialists' evidence into the "
            "bounded context the synthesis and judge see."
        ),
        calls_llm=False,
        tools=(),
    ),
    RoleDefinition(
        role=AgentRole.EVALUATION,
        name="Evaluation judge",
        description=(
            "Cross-cutting stage: scores the draft's confidence; below the "
            "floor the planner replans (bounded), otherwise the run cannot "
            "conclude rather than guessing."
        ),
        calls_llm=True,
        tools=(),
    ),
    RoleDefinition(
        role=AgentRole.GUARDRAIL,
        name="Guardrail",
        description=(
            "Cross-cutting stage: PII and prompt-injection screening on the "
            "way in and the way out; a violation hard-stops the run."
        ),
        calls_llm=False,
        tools=(),
    ),
    RoleDefinition(
        role=AgentRole.REPORT_GENERATION,
        name="Report generation",
        description=(
            "Runs only after human approval at the HITL gate: turns the "
            "approved draft into the report a human signs off."
        ),
        calls_llm=True,
        tools=("submit_finding_draft",),
    ),
    RoleDefinition(
        role=AgentRole.RAY_ACTIONS,
        name="Ray actions",
        description=(
            "Direct-action dispatcher for Ray chat: a request naming "
            "one specific data operation (import, scan, report) runs it "
            "directly instead of the full investigation pipeline."
        ),
        calls_llm=False,
        tools=(
            "import_transactions",
            "run_risk_scan",
            "compute_risk_scores",
            "resolve_vendors",
            "generate_report",
            "generate_embeddings",
        ),
    ),
)


def role_definition(role: AgentRole) -> RoleDefinition:
    """The definition for one role; raises KeyError for an unknown role
    rather than inventing a definition."""
    for definition in ROLE_DEFINITIONS:
        if definition.role is role:
            return definition
    raise KeyError(f"Unknown agent role {role!r}.")
