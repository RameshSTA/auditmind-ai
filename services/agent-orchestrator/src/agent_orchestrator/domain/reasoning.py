"""Wave 5 domain entities — transparent reasoning, specialist subagents,
versioned procedure packs (skills), deterministic hooks, and the Audit
Constitution.

These are frozen dataclasses (the same immutable-entity convention the rest
of this service uses). Two rules run through all of them:

* A reasoning trace is a *summarised* record, never a verbatim
  chain-of-thought dump. The entity carries structured fields only —
  what was considered, what was ruled out and why, confidence, and what
  would change the conclusion — so there is no field a caller could fill
  with raw model thinking even by accident.
* A subagent runs in its own context and returns a summary. The entity
  records the role, the model alias that ran it, and the summary — never
  the subagent's full transcript.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class ThinkingEffort(str, Enum):
    """Thinking budget per investigation step (the adaptive-thinking
    scale from the multi-model research report, B1).

    The value is the *cap* on thinking tokens for one step, not a
    target the model must spend: a cheap step that finishes early costs
    less than its cap. ``MAX`` is the per-step ceiling; the per-run
    ceiling lives in :class:`ReasoningService` (``run_thinking_cap``).
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    MAX = "max"


#: Thinking-token cap per step, per effort level.
EFFORT_THINKING_BUDGETS: dict[ThinkingEffort, int] = {
    ThinkingEffort.LOW: 1_024,
    ThinkingEffort.MEDIUM: 4_096,
    ThinkingEffort.HIGH: 16_384,
    ThinkingEffort.MAX: 65_536,
}

#: The default per-run thinking cap (sum of thinking tokens across a
#: run's steps). A run that would exceed it stops with an abstention
#: trace instead of spending further — a cap is a hard stop, not a
#: suggestion.
DEFAULT_RUN_THINKING_CAP_TOKENS = 100_000

#: Confidence below which effort escalates one level (and, at MAX, the
#: trace records an abstention instead of a conclusion).
LOW_CONFIDENCE_THRESHOLD = 0.5

#: Confidence below which a finding is not drafted at all — the trace
#: records an abstention and the run stops.
ABSTAIN_CONFIDENCE_THRESHOLD = 0.3


class SubagentRole(str, Enum):
    """Specialist subagent roles (research report B1 / Q1b).

    Each role is bound to one Wave 1 router alias in
    :data:`SUBAGENT_MODEL_ALIASES` — never a hardcoded vendor model.
    """

    EXPLORER = "explorer"
    REVIEWER = "reviewer"
    ADJUDICATOR = "adjudicator"
    # Wave 8: the second-model challenger. The reviewer challenges with the
    # *same* model that drafted (``audit-primary``); the challenger is a
    # *different* model (``audit-long-doc``) asked the same question, so a
    # high-risk finding is cross-checked rather than self-reviewed.
    CHALLENGER = "challenger"


#: Wave 1 router alias per subagent role. Explorer is the cheap tier
#: (parallel exploration), reviewer is the primary tier (read-only
#: challenge), adjudicator is the escalation tier (high-risk findings
#: and disagreements only), challenger is the long-document tier
#: (the second model in a second-model challenge).
SUBAGENT_MODEL_ALIASES: dict[SubagentRole, str] = {
    SubagentRole.EXPLORER: "audit-cheap",
    SubagentRole.REVIEWER: "audit-primary",
    SubagentRole.ADJUDICATOR: "audit-escalation",
    SubagentRole.CHALLENGER: "audit-long-doc",
}


class SubagentVerdict(str, Enum):
    """What a subagent concluded about the material it was given."""

    AGREE = "agree"
    CHALLENGE = "challenge"
    ABSTAIN = "abstain"


class HookName(str, Enum):
    """Deterministic, blocking, non-LLM guardrails (the Claude Code
    hooks pattern). A hook fires regardless of model output — it is
    algorithmic, never a model judgement."""

    PII_SCAN = "pii_scan"
    CITATION_CHECK = "citation_check"
    NO_POSTING = "no_posting"
    CONSTITUTION = "constitution"


@dataclass(frozen=True)
class RuledOut:
    """One line of reasoning that was considered and rejected — the
    claim and the reason it was ruled out. This is what makes a trace
    reviewable: a reviewer can see the alternatives, not just the
    conclusion."""

    claim: str
    reason: str


@dataclass(frozen=True)
class ReasoningTrace:
    """One summarised reasoning trace for one investigation step
    (``agent.reasoning_traces``).

    Stored with a finding (``finding_id``) so the review UI can answer
    "How did Ray reason about this?" — or with a run step
    (``run_id``/``step_name``) when no finding exists yet. ``summary``
    is the *summarised* reasoning: a short structured paragraph, never
    raw chain-of-thought. ``thinking_tokens`` is the thinking budget
    actually spent on the step (0 when the trace was recorded without a
    model call, e.g. a deterministic compaction or a hook outcome).
    """

    id: str
    engagement_id: str
    step_name: str
    effort: ThinkingEffort
    model_alias: str
    considered: tuple[str, ...]
    ruled_out: tuple[RuledOut, ...]
    confidence: float
    what_would_change: str
    summary: str
    run_id: str | None = None
    finding_id: str | None = None
    thinking_tokens: int = 0
    abstained: bool = False
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0.0 and 1.0")
        if not self.considered:
            raise ValueError("a reasoning trace must record what was considered")
        if self.thinking_tokens < 0:
            raise ValueError("thinking_tokens must not be negative")
        if self.effort not in EFFORT_THINKING_BUDGETS:
            raise ValueError(f"unknown thinking effort {self.effort!r}")
        if self.thinking_tokens > EFFORT_THINKING_BUDGETS[self.effort]:
            raise ValueError(
                f"thinking_tokens {self.thinking_tokens} exceeds the "
                f"{self.effort.value} per-step cap "
                f"{EFFORT_THINKING_BUDGETS[self.effort]}"
            )


@dataclass(frozen=True)
class SubagentActivity:
    """One specialist subagent run (``agent.subagent_activities``).

    The subagent ran in its own context (its own message list, its own
    model alias) and returned a summary to the orchestrator — the
    summary is what is stored here, never the subagent's transcript.
    ``verdict`` is ``challenge`` when the reviewer disagreed with the
    draft it was given; a challenge is what routes a finding to the
    adjudicator.
    """

    id: str
    engagement_id: str
    role: SubagentRole
    model_alias: str
    task: str
    summary: str
    verdict: SubagentVerdict
    run_id: str | None = None
    finding_id: str | None = None
    confidence: float | None = None
    challenge_notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0.0 and 1.0")


@dataclass(frozen=True)
class CompactionEvent:
    """One summarise-and-continue event for a long investigation
    (``agent.compaction_events``).

    When a run's context grows past the compaction threshold, the
    orchestrator summarises the steps so far into ``summary`` and
    continues from it — the full step history stays in the LangGraph
    checkpoint and the step trace, the compaction only replaces what
    the *next* steps carry forward. Logged here so a reviewer can see
    exactly when context was compacted and what was kept.
    """

    id: str
    engagement_id: str
    run_id: str
    steps_compacted: int
    tokens_before: int
    tokens_after: int
    summary: str
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.steps_compacted < 1:
            raise ValueError("a compaction must compact at least one step")
        if self.tokens_before < 0 or self.tokens_after < 0:
            raise ValueError("token counts must not be negative")


@dataclass(frozen=True)
class SkillStep:
    """One step of a versioned procedure pack."""

    title: str
    instruction: str
    checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillPack:
    """One versioned procedure pack (``agent.skill_packs``) — a named
    audit procedure with steps, checks, and expected evidence, versioned
    in the database with the prompt-registry pattern (draft → promote →
    active, one active version per name).

    An investigation invokes a skill by name; the run records which
    skill *version* was used (see :class:`SkillInvocation`), so a
    reviewer can replay exactly which procedure produced a finding.
    """

    id: str
    name: str
    version: int
    title: str
    description: str
    steps: tuple[SkillStep, ...]
    expected_evidence: tuple[str, ...]
    status: str  # "draft" | "active" | "archived"
    created_by: str | None = None
    created_at: datetime | None = None
    promoted_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.name or any(c.isspace() for c in self.name):
            raise ValueError("skill name must be a non-empty slug without spaces")
        if not self.steps:
            raise ValueError("a skill pack must contain at least one step")


@dataclass(frozen=True)
class SkillInvocation:
    """One invocation of a skill pack inside a run
    (``agent.skill_invocations``) — which skill version ran, and what it
    produced. Append-only: an invocation is a fact about a run, never
    edited after the fact."""

    id: str
    engagement_id: str
    run_id: str
    skill_name: str
    skill_version: int
    status: str  # "invoked" | "completed" | "failed"
    result_summary: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class HookEvent:
    """One deterministic hook outcome (``agent.hook_events``).

    A hook failure *blocks* the action it guarded — the event is the
    durable record of the block (or the pass, for a complete trail).
    ``action`` names what was guarded (``pre_llm_use`` — before an LLM
    call's output is used; ``pre_write`` — before any write).
    """

    id: str
    engagement_id: str
    hook: HookName
    action: str
    passed: bool
    detail: str
    run_id: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class ConstitutionVersion:
    """One version of the Audit Constitution
    (``agent.constitution_versions``) — the written principles enforced
    in the system prompt, the judge, and human sign-off, and published
    to buyers in the Trust Centre.

    Versioned exactly like prompts: a new version starts as a draft,
    ``promote`` makes it the single active version (archiving the
    previous one). Global (no ``engagement_id``): one constitution
    governs every engagement, so the table's RLS policy is deliberately
    permissive and the API layer gates writes to Auditor /
    ComplianceManager JWT roles, the same as prompt versions.
    """

    id: str
    version: int
    title: str
    content: str
    principles: tuple[str, ...]
    status: str  # "draft" | "active" | "archived"
    created_by: str | None = None
    created_at: datetime | None = None
    promoted_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.principles:
            raise ValueError("a constitution version must state its principles")
        if not self.content.strip():
            raise ValueError("constitution content must not be empty")


def next_effort(effort: ThinkingEffort) -> ThinkingEffort | None:
    """The next effort level up, or ``None`` when already at MAX —
    escalation stops at the ceiling and the trace records an abstention
    instead."""
    order = (
        ThinkingEffort.LOW,
        ThinkingEffort.MEDIUM,
        ThinkingEffort.HIGH,
        ThinkingEffort.MAX,
    )
    index = order.index(effort)
    return order[index + 1] if index + 1 < len(order) else None


def escalate_or_abstain(
    *, effort: ThinkingEffort, confidence: float
) -> tuple[ThinkingEffort | None, bool]:
    """Effort escalation on low confidence: returns ``(next_effort,
    abstain)``. Below the abstain threshold the answer is not drafted
    at all (``abstain=True``); below the low-confidence threshold the
    effort escalates one level; at MAX with low confidence there is
    nowhere left to escalate, so it abstains too."""
    if confidence < ABSTAIN_CONFIDENCE_THRESHOLD:
        return None, True
    if confidence < LOW_CONFIDENCE_THRESHOLD:
        nxt = next_effort(effort)
        if nxt is None:
            return None, True
        return nxt, False
    return effort, False
