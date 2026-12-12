"""Domain entities for the Risk & Anomaly Detection context.

Plain, framework-free dataclasses — no SQLAlchemy, no FastAPI, the same layering convention every
prior context established.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any


class AnomalyType(str, Enum):
    """The rule engine's checks — the first, non-ML tier of the fraud-scoring ensemble.
    Isolation Forest / HDBSCAN / the weighted combiner are later, ML-dependent tiers of the same
    design. ``SPLIT_PAYMENT`` and ``VENDOR_EMPLOYEE_MATCH`` were added in Wave 3 (Phase 1);
    see ``risk/application/rule_catalog.py`` for each rule's definition, threshold,
    population, and expected false-positive rate."""

    BENFORD_DEVIATION = "benford_deviation"
    DUPLICATE_PAYMENT = "duplicate_payment"
    THRESHOLD_STRUCTURING = "threshold_structuring"
    ROUND_DOLLAR = "round_dollar"
    SPLIT_PAYMENT = "split_payment"
    VENDOR_EMPLOYEE_MATCH = "vendor_employee_match"


class AnomalySeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AnomalyStatus(str, Enum):
    """``open`` / ``true_positive`` / ``false_positive`` — the schema's status column, feeding
    the reviewer-disposition requirement."""

    OPEN = "open"
    TRUE_POSITIVE = "true_positive"
    FALSE_POSITIVE = "false_positive"


@dataclass(frozen=True)
class Transaction:
    id: str
    engagement_id: str
    source_system: str
    amount: Decimal
    currency: str
    transaction_date: date
    # Original ERP record, preserved verbatim for evidentiary traceability. The rule engine reads
    # a `vendor_name` key from here rather than a dedicated column — entity resolution
    # (`vendor_entity_id` pointing at `kg.entity_resolution_map`) needs Neo4j, which isn't wired
    # up in every environment; raw_payload is the only source of a vendor identifier until then.
    raw_payload: dict[str, Any]
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Anomaly:
    id: str
    engagement_id: str
    anomaly_type: AnomalyType
    severity: AnomalySeverity
    status: AnomalyStatus
    detected_at: datetime
    # Nullable: a Benford's Law deviation is a population-level verdict (run over a group of
    # transactions, not one), so it has no single transaction to attach to. Duplicate-payment and
    # threshold/round-dollar anomalies are always per-transaction and always set this.
    transaction_id: str | None = None
    # The specific evidence behind the flag (e.g. the Benford MAD score and digit distribution, or
    # the matched duplicate transaction's id) — feeds the "contributing factors" requirement, the
    # same explainability principle `risk.risk_scores.contributing_factors` exists for.
    details: dict[str, Any] = field(default_factory=dict)
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    # The auditor's reason for the disposition ("confirmed duplicate — see INV-10456"
    # or "dismissed — legitimate repeat order"). Recorded at disposition time and
    # surfaced in the feedback loop; a disposition without a reason is allowed for
    # confirmations but the reason is what makes a dismissal auditable.
    disposition_reason: str | None = None


@dataclass(frozen=True)
class DataQualityReportRecord:
    """One persisted data-quality report for one transaction-import batch.

    Distinct from ``risk.application.data_quality.DataQualityReport`` (the pure, in-memory
    check outcome): this is the stored audit row. ``batch_id`` is generated per import and
    identifies the batch; ``id`` is this report row's own primary key. ``issues`` is the
    JSONB payload — a list of ``{record_index, field, code, severity, message}`` dicts —
    stored verbatim from the check so a failed import stays auditable after the fact.
    Append-only by design: no update/delete path exists (see the migration's grants).
    """

    id: str
    engagement_id: str
    batch_id: str
    total_records: int
    error_count: int
    warning_count: int
    is_valid: bool
    issues: tuple[dict[str, Any], ...]
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class RiskScore:
    """The weighted-linear risk combiner's output — one row per subject per model version.
    ``subject_type`` is polymorphic (transaction / vendor / control); currently only
    ``subject_type == "transaction"`` rows are ever produced."""

    id: str
    engagement_id: str
    subject_type: str
    subject_id: str
    score: Decimal
    score_version: str
    contributing_factors: dict[str, Any]
    computed_at: datetime


#: The four signals the combiner weights — a model version must supply exactly
#: these keys. Kept in the domain (not the application) so the registry's
#: validation and the combiner share one source of truth.
COMBINER_SIGNAL_KEYS: tuple[str, ...] = (
    "rule_engine",
    "isolation_forest",
    "hdbscan_cohort",
    "graph_centrality",
)


@dataclass(frozen=True)
class ModelVersion:
    """One registered fraud-ensemble version: a version string, the four
    combiner weights, and lifecycle flags. Exactly one version is active at a
    time; the active version's weights and version string are what
    ``compute_risk_scores`` writes into ``risk_scores``. Archived versions are
    kept for audit (which weights produced which scores) but cannot be
    promoted again."""

    id: str
    version: str
    weights: dict[str, float]
    is_active: bool
    is_archived: bool
    notes: str | None
    created_by: str | None
    created_at: datetime


@dataclass(frozen=True)
class DriftBucket:
    """One score bucket's share under two model versions, plus its PSI
    contribution. A bucket with zero scores under either version is smoothed
    to a small epsilon for the PSI term (see ``RiskService.model_drift``) —
    the reported shares are the true shares, the smoothing only keeps the
    log term finite."""

    bucket: str
    expected_share: float
    actual_share: float
    psi_contribution: float


@dataclass(frozen=True)
class ModelDrift:
    """Score-distribution drift between the two most recent score versions
    that have scores in this engagement. ``None`` fields mean there is nothing
    to compare yet (fewer than two versions, or too few scores)."""

    older_version: str | None
    newer_version: str | None
    older_count: int
    newer_count: int
    older_mean: float | None
    newer_mean: float | None
    psi: float | None
    buckets: list[DriftBucket]


@dataclass(frozen=True)
class CalibrationBucket:
    """One score decile: how many transactions scored there, and what fraction
    of the *flagged* ones in it a human later confirmed as a true positive.
    The ground truth is the same proxy ``model_validation`` uses — an anomaly
    dispositioned ``true_positive`` — so a bucket with no flagged transactions
    has ``confirmed_rate=None`` (no evidence), not 0 (evidence of none)."""

    bucket: str
    transaction_count: int
    flagged_count: int
    confirmed_rate: float | None


@dataclass(frozen=True)
class ModelCalibration:
    """Calibration of the current scores: score deciles against the human
    confirmed-true-positive rate among flagged transactions in each decile."""

    score_version: str | None
    buckets: list[CalibrationBucket]


class ExperimentStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class ExperimentRun:
    """One MLflow-style experiment run: a named training/evaluation attempt
    for one model, with its hyperparameters (``params``) and measured
    outcomes (``metrics``) stored as JSON. Runs are engagement-scoped so
    experiments never leak across engagements; metrics must be numeric."""

    id: str
    engagement_id: str
    name: str
    model_name: str
    model_version_id: str | None
    params: dict[str, Any]
    metrics: dict[str, float]
    status: ExperimentStatus
    created_by: str | None
    created_at: datetime
    updated_at: datetime | None = None


class EndpointStatus(str, Enum):
    CREATING = "creating"
    ACTIVE = "active"
    INACTIVE = "inactive"
    FAILED = "failed"


@dataclass(frozen=True)
class ModelEndpoint:
    """A serving endpoint for one registered model version: the stable name a
    client calls, the version it serves, and its lifecycle status. The
    ``url`` is the deployment address when one exists (None until the model
    is actually deployed — an endpoint is never advertised as live before
    it is). Status transitions are enforced by the service, not the client."""

    id: str
    engagement_id: str
    name: str
    model_version_id: str
    status: EndpointStatus
    url: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime | None = None


@dataclass(frozen=True)
class MlFeatureReason:
    """One plain-English reason an ML flag fired — one of the top-3 contributing
    features behind a risk score, ranked by strength. ``evidence`` carries the
    numbers the sentence quotes, so the reason is checkable, not just plausible."""

    rank: int
    feature: str
    text: str
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class MlExplanation:
    """The top-3-feature explanation for one stored risk score: the score itself
    plus the three strongest plain-English reasons it fired. Distinct from
    ``RiskScoreExplanation`` (per-*signal* contributions that sum to the score):
    this is per-*feature* — what about this transaction looked anomalous."""

    score_id: str
    engagement_id: str
    subject_type: str
    subject_id: str
    score: Decimal
    score_version: str
    reasons: tuple[MlFeatureReason, ...]
    computed_at: datetime


@dataclass(frozen=True)
class ExplanationDriver:
    """One factual driver behind an anomaly explanation — produced by the
    engine (rule engine / ML ensemble / ledger facts), never by an LLM.

    ``driver_id`` is from the fixed vocabulary in
    ``risk.application.anomaly_explanations`` (the same feature names
    ``ml_explanations`` uses, plus ledger facts like weekend/period-end
    posting). ``evidence`` carries the numbers the sentence quotes, so the
    driver is checkable, not just plausible. An LLM verbalisation may only
    cite driver ids from this list — citing any other driver is a defect
    (see ``validate_verbalisation``)."""

    driver_id: str
    label: str
    text: str
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ExplanationSourceLink:
    """A link to the exact source behind a driver — a ledger line
    (transaction) or the stored risk score. Only ids that exist are ever
    listed: no document link is invented when no document is linked."""

    kind: str
    subject_id: str
    label: str


@dataclass(frozen=True)
class AnomalyExplanation:
    """The full explanation for one flagged anomaly (Wave 8, research
    report Q2g): a plain-language summary, the engine-produced drivers with
    their numbers, links to the exact ledger lines, what would disprove it,
    and a confidence with a "why not higher/lower" note.

    The summary and drivers are built deterministically from the engine's
    own outputs. An LLM may *verbalise* them (citing ``[driver:<id>]``) but
    may never invent a reason — ``validate_verbalisation`` enforces that.
    ``cost_of_waiting`` is the ACFE-benchmark figure (months undetected ×
    $9,900/month), labelled as a benchmark, never a prediction."""

    anomaly_id: str
    engagement_id: str
    anomaly_type: AnomalyType
    severity: AnomalySeverity
    status: AnomalyStatus
    transaction_id: str | None
    summary: str
    drivers: tuple[ExplanationDriver, ...]
    numbers: dict[str, object]
    source_links: tuple[ExplanationSourceLink, ...]
    counter_evidence: tuple[str, ...]
    confidence: str
    confidence_note: str
    cost_of_waiting: dict[str, object]
    generated_at: datetime


@dataclass(frozen=True)
class VerbalisationSettings:
    """One engagement's LLM verbalisation toggle (Wave B,
    ``risk.verbalisation_settings``): whether the LLM leg may verbalise
    that engagement's anomaly explanations. Default off — no row means
    disabled. ``eval_pending`` is true from the moment the setting changes
    until the next standing-eval run completes, so the UI can show that
    the published numbers predate the current settings."""

    engagement_id: str
    llm_verbalisation_enabled: bool = False
    enabled_by: str | None = None
    enabled_at: datetime | None = None
    eval_pending: bool = False
    updated_at: datetime | None = None


@dataclass(frozen=True)
class RuleConfig:
    """One approved rule-threshold override — the rule-config store. A row exists
    only when a human has approved a feedback suggestion (or an admin set a value
    through the same approval path): the absence of a row means "engine defaults",
    never a missing configuration. ``config`` holds only the overridden keys
    (e.g. ``{"structuring_floor_pct": 0.98}``); everything else keeps its default.
    The store is global (one engine for the whole deployment), like the model
    registry; ``updated_by`` is who approved it, for the audit trail."""

    rule: str
    config: dict[str, Any]
    updated_by: str | None
    updated_at: datetime


#: The rule-config keys the engine honours, with their defaults — one source of
#: truth shared by the feedback suggester, the scan, and the standing eval.
RULE_CONFIG_DEFAULTS: dict[str, dict[str, Any]] = {
    "threshold_structuring": {
        "structuring_threshold": "10000",
        "structuring_floor_pct": 0.95,
    },
    "duplicate_payment": {"date_proximity_days": 3},
    "split_payment": {"window_days": 14, "structuring_floor_pct": 0.95},
}


@dataclass(frozen=True)
class SignalContribution:
    """One ensemble signal's part in a score: its normalised value, its
    weight, and its weighted contribution to the final score. The
    contributions sum to the final score — that is the property that makes
    the explanation checkable, not just plausible."""

    signal: str
    value: float
    weight: float
    weighted_contribution: float


@dataclass(frozen=True)
class RiskScoreExplanation:
    """The explainable form of one stored risk score: the score itself plus
    the per-model contributions that produced it, with the fixed default
    weights (0.40 / 0.30 / 0.15 / 0.15) or the registered version's weights
    that were in force when the score was computed."""

    score_id: str
    engagement_id: str
    subject_type: str
    subject_id: str
    score: Decimal
    score_version: str
    contributions: list[SignalContribution]
    final_score: float
    computed_at: datetime
