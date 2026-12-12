"""Domain entities for the Trust Pack context (Wave 4).

Plain, framework-free dataclasses — this module imports nothing from
SQLAlchemy, FastAPI, or any other infrastructure concern (domain never
depends on infrastructure).

A model card is a *generated* value object, not a stored claim: it is built
from the Wave 1 registry row (pinned vendor id, provider, residency, INDEX
pricing) plus the latest measured eval numbers, so a card can never state a
score no run measured. Where nothing was measured, the score fields are
``None`` and the card says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class Soc2ControlStatus(str, Enum):
    """The honest state of one SOC 2 control."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    IMPLEMENTED = "implemented"


class ReadinessStepStatus(str, Enum):
    """The honest state of one step on the road to SOC 2 Type II.

    ``complete`` is never a claim on its own: the service refuses it until
    the step's evidence is recorded (an owner and an engagement letter for
    auditor selection, a dated 3–12 month window for the observation
    start, a report reference for both reports, and the calendar having
    actually run out for the observation period). ``blocked`` means the
    step cannot proceed — it is a state, not a failure to report.
    """

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    COMPLETE = "complete"


#: The eight readiness steps, in the order the work happens. The service
#: enforces the order: a step may only be marked complete once every
#: earlier step is complete.
READINESS_STEP_ORDER: tuple[str, ...] = (
    "auditor-selection",
    "observation-window-start",
    "evidence-collection",
    "control-testing",
    "exceptions-remediation",
    "type-i-report",
    "type-ii-observation",
    "type-ii-report",
)


class ReportRequestStatus(str, Enum):
    """Where a SOC 2 report request stands. There is no ``fulfilled`` state
    to reach until a Type II observation completes — a request can sit at
    ``requested`` or ``under_nda`` honestly for months."""

    REQUESTED = "requested"
    UNDER_NDA = "under_nda"
    FULFILLED = "fulfilled"
    DECLINED = "declined"


class EvalReportStatus(str, Enum):
    PUBLISHED = "published"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class Soc2Control:
    """One row of the SOC 2 readiness checklist, mapped to a Trust Services
    Criteria family (``criterion``: CC6 / CC7 / CC8 / PI / C).

    ``observation_started_at`` / ``observation_ends_at`` are only set on the
    Type II clock row — a control whose observation window has begun. A
    ``None`` start on that row means the 3–12 month clock has not started,
    and the Trust Centre shows exactly that.
    """

    id: str
    criterion: str
    control_code: str
    title: str
    description: str
    status: Soc2ControlStatus
    evidence: str
    evidence_link: str
    notes: str = ""
    observation_started_at: datetime | None = None
    observation_ends_at: datetime | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class TypeIiReadinessStep:
    """One step on the road to SOC 2 Type II, tracked in the Trust Centre.

    ``report_reference`` is the auditor's report reference (firm, report
    id, period covered) — it is the only thing that may ever mark the
    Type II report step complete, and there is no "certified" flag
    anywhere else. ``observation_months`` is set only on the
    observation-window-start step (3–12); ``started_at`` / ``completed_at``
    are the real dates the work started and finished, never backfilled
    by a status edit.
    """

    id: str
    step_code: str
    title: str
    description: str
    status: ReadinessStepStatus
    owner: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    evidence_link: str = ""
    notes: str = ""
    report_reference: str | None = None
    observation_months: int | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class SubProcessor:
    """One sub-processor that receives customer data.

    ``trains_on_customer_data`` is ``False`` where the vendor's published
    commercial terms say customer data is not used for training, ``None``
    where the question does not apply (Xero is not an LLM provider).
    ``notes`` always states the basis of the row (vendor terms as published
    Dec 2026; the signed DPA governs).
    """

    id: str
    provider: str
    purpose: str
    data_handled: str
    trains_on_customer_data: bool | None
    retention: str
    residency: str
    notes: str = ""


@dataclass(frozen=True)
class ConstitutionPublication:
    """The active Audit Constitution as published to buyers in the Trust
    Centre (Wave 5).

    Single source of truth: the agent service's
    ``agent.constitution_versions`` (active version). The Trust Centre
    never keeps its own copy of the text — it reads the active row, so a
    promoted constitution version appears here with no second edit.
    ``enforced_by`` is the enforcement checklist from the constitution
    itself (system prompt, judge, deterministic hooks, human sign-off).
    """

    id: str
    version: int
    title: str
    content: str
    principles: tuple[str, ...]
    enforced_by: tuple[str, ...]
    published_at: datetime | None = None


@dataclass(frozen=True)
class ReportRequest:
    """A request for the SOC 2 report under NDA. Recording the request is
    all the product does — it never implies a report exists to send."""

    id: str
    requester_name: str
    requester_email: str
    organisation: str
    status: ReportRequestStatus
    requested_by: str | None = None
    notes: str | None = None
    requested_at: datetime | None = None
    fulfilled_at: datetime | None = None


@dataclass(frozen=True)
class EvalReportModelRow:
    """One model's measured numbers inside a published eval report.

    Every metric is ``None`` where the run could not measure it — a
    retrieval-only run reports no precision, no cost, no latency — never a
    zero that would read as a measured failure. ``false_positive_rate`` is
    the rule engine's rate on the labelled sample population (total false
    positives over total flagged, across measurable rules), ``None`` when
    the run's rule metrics had no labels.
    """

    model_alias: str
    run_id: str | None
    run_at: datetime | None
    case_count: int | None
    pass_count: int | None
    citation_precision: float | None
    citation_recall: float | None
    abstention_rate: float | None
    canary_cases: int | None
    false_positive_rate: float | None
    cost_per_task_usd: float | None
    latency_p50_ms: float | None
    latency_p95_ms: float | None


@dataclass(frozen=True)
class EvalReport:
    """A published quarterly eval report — a snapshot, not a live query, so
    what a reader saw is what stays published even as new runs land."""

    id: str
    engagement_id: str
    period: str
    method: str
    golden_set: str
    known_limits: str
    per_model: tuple[EvalReportModelRow, ...] = ()
    published_by: str | None = None
    status: EvalReportStatus = EvalReportStatus.PUBLISHED
    published_at: datetime | None = None


@dataclass(frozen=True)
class ModelCard:
    """A per-model card, generated from registry + eval data.

    ``intended_use`` and ``known_limits`` describe the alias's configured
    role (Wave 1 lineup) — config facts, not performance claims. ``eval``
    carries the measured numbers (or ``None`` when unmeasured, with
    ``eval_run_id`` naming the run that measured them). ``pricing`` is
    INDEX data from the registry row, labelled as such wherever shown.
    """

    alias: str
    vendor_model_id: str
    provider: str
    role: str
    status: str
    residency: str
    residency_note: str
    intended_use: str
    known_limits: str
    data_handling: str
    eval_scores: dict[str, Any] | None = None
    eval_run_id: str | None = None
    index_pricing: dict[str, Any] | None = None
    pricing_source: str | None = None
    pricing_basis: str = "INDEX"
    approver: str | None = None
    deployed_at: datetime | None = None


@dataclass(frozen=True)
class RegistryVersionRow:
    """One ``agent.llm_model_versions`` row as the trust pack reads it —
    the minimal projection the cards need, nothing more."""

    id: str
    alias: str
    vendor_model_id: str
    provider: str
    status: str
    alias_role: str
    residency: str
    eval_scores: dict[str, Any] | None = None
    eval_run_id: str | None = None
    approver: str | None = None
    deployed_at: datetime | None = None
    index_pricing: dict[str, Any] | None = None
    pricing_source: str | None = None


@dataclass(frozen=True)
class StandingRunRow:
    """One ``agent.eval_runs`` standing run as the trust pack reads it —
    the aggregate plus the run's identity, so cards and reports can cite
    the exact run behind every number."""

    id: str
    engagement_id: str
    model_alias: str | None
    eval_mode: str
    case_count: int
    pass_count: int
    aggregate: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
