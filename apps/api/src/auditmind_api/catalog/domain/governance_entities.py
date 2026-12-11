"""Wave 6 governed-catalog domain entities.

The governed evidence catalog (Unity Catalog pattern, Postgres-sized):
every asset is a named, permissioned, lineage-tracked object. An asset is
*not* a copy of the thing it governs — ``source_table`` / ``source_id``
point at the real row (a document, a model version, a finding) and the
catalog layers ownership, permissions and lineage on top of it.

Permissions are engagement-role lists. An empty ``read_roles`` means "every
engagement member may read" (the same default the dataset catalog already
uses); a non-empty list restricts reads to those roles. Writes always need
an explicit role in ``write_roles`` *and* the route-level author role —
the service enforces both, so a permissioned asset can never be widened
by a caller who only passes the route gate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# The asset types the catalog governs. Adding a type means adding it here
# and, where the asset has a source row, a derivation in the registry sync.
ASSET_TYPES: tuple[str, ...] = (
    "document",
    "table",
    "model",
    "prompt",
    "finding",
    "report",
    "skill",
    "eval_run",
    "job_run",
    "ask_answer",
)

# Scheduled-job kinds. These name the existing Wave 2 job machinery the job
# drives — the catalog records schedules and runs, it does not run anything.
JOB_KINDS: tuple[str, ...] = ("ingestion", "xero_sync", "monitoring", "eval")

JOB_RUN_STATUSES: tuple[str, ...] = ("running", "succeeded", "failed")

#: The router alias that verbalises "Ask the engagement" answers. Numbers
#: are always computed by deterministic SQL; the alias names the model that
#: would verbalise them when a live gateway call is available. With no live
#: LLM configured the verbalisation is a fixed template sentence — the
#: answer says so, rather than pretending a model wrote it.
ASK_VERBALISER_ALIAS = "audit-primary"

#: Promotion-gate thresholds (Wave 1, held-out golden set). A model version
#: may be promoted to Champion only when every check passes *and* a human
#: approves. Rollback to a previously-serving version skips the gate.
PROMOTION_GATE: dict[str, float] = {
    "citation_precision_min": 0.80,
    "citation_recall_min": 0.80,
    "abstention_rate_min": 0.80,
    "cost_per_task_max_usd": 1.00,
    "latency_p95_max_s": 60.0,
}


@dataclass(frozen=True)
class CatalogAsset:
    """One governed asset: a name, an owner, permissions, and a link to the
    row it governs (when one exists)."""

    id: str
    engagement_id: str
    asset_type: str
    name: str
    source_table: str | None = None
    source_id: str | None = None
    owner: str | None = None
    description: str | None = None
    read_roles: list[str] = field(default_factory=list)
    write_roles: list[str] = field(default_factory=list)
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    latest_version_no: int | None = None

    def can_read(self, role: str) -> bool:
        """Empty read_roles means every engagement member may read."""
        return not self.read_roles or role in self.read_roles

    def can_write(self, role: str) -> bool:
        return role in self.write_roles


@dataclass(frozen=True)
class AssetVersion:
    """One immutable version of an asset. ``snapshot`` is the full state at
    that version; ``content_hash`` covers the snapshot alone, ``entry_hash``
    covers the snapshot plus the previous version's hash, so any edit to any
    version breaks every later hash. ``supersedes_version_id`` links a
    correction to the version it replaces — history is never mutated."""

    id: str
    asset_id: str
    engagement_id: str
    version_no: int
    snapshot: dict[str, object]
    content_hash: str
    prev_hash: str
    entry_hash: str
    supersedes_version_id: str | None = None
    note: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class AssetLineageLink:
    """One parent → child lineage edge between two assets, with the
    relation that produced it (``chunked into``, ``cited by`` ...)."""

    id: str
    engagement_id: str
    parent_asset_id: str
    child_asset_id: str
    relation: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class AssetLineageView:
    """The lineage view for one asset: its ancestors, its descendants, and
    the edges between them — the per-asset graph the catalog UI draws."""

    asset: CatalogAsset
    ancestors: list[CatalogAsset]
    descendants: list[CatalogAsset]
    edges: list[AssetLineageLink]


@dataclass(frozen=True)
class ScheduledJob:
    """A scheduled ingestion / sync / monitoring / eval job: its kind, its
    cron-style schedule, and whether it is enabled. The catalog records the
    schedule; the Wave 2 machinery executes it."""

    id: str
    engagement_id: str
    name: str
    kind: str
    schedule: str
    enabled: bool = True
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class JobRun:
    """One execution of a job — scheduled or ad-hoc. Retries are separate
    rows with a higher ``attempt``. A failed run with ``alert_sent`` is one
    the team was told about, not a silent failure in a queue."""

    id: str
    engagement_id: str
    job_id: str | None
    kind: str
    status: str
    attempt: int = 1
    duration_ms: int | None = None
    error: str | None = None
    alert_sent: bool = False
    created_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class RegistryModelEntry:
    """One model in the unified registry — an LLM version from the Wave 1
    registry, or a fraud-ensemble version from the risk registry. The
    catalog does not own promotion (the owning context does); it shows the
    promotion gate, the eval history and the rollback target in one place,
    so a partner can see *why* a model is Champion."""

    id: str
    kind: str  # "llm" or "ensemble"
    alias: str
    vendor_model_id: str | None
    provider: str | None
    status: str
    alias_role: str  # champion / challenger
    traffic_share: int = 0
    eval_scores: dict[str, object] = field(default_factory=dict)
    approver: str | None = None
    deployed_at: datetime | None = None
    rollback_target_id: str | None = None
    residency: str | None = None
    eval_run_count: int = 0
    promotion_gate: dict[str, object] = field(default_factory=dict)

    def gate_passed(self) -> bool:
        return bool(self.promotion_gate.get("passed", False))


@dataclass(frozen=True)
class RegistryPromptEntry:
    """One prompt version in the unified registry — from ``agent.prompt_versions``."""

    id: str
    role: str
    version: int
    model_alias: str
    status: str
    created_by: str | None = None
    created_at: datetime | None = None
    promoted_at: datetime | None = None


@dataclass(frozen=True)
class GatewayEvent:
    """One LiteLLM gateway call, as the catalog shows it: which model served
    which request, for which principal and engagement, at what cost, under
    which budget — and whether a fallback served it instead."""

    id: str
    engagement_id: str
    user_id: str
    model_alias: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    cost_usd: float | None
    fallback_used: bool
    fallback_model: str | None
    created_at: datetime | None = None


@dataclass(frozen=True)
class GatewaySpendSummary:
    """Trailing-24h gateway spend for one engagement, per model alias, with
    the hard budget cap the Wave 1 gateway enforces. The cap lives in the
    agent orchestrator's per-engagement AI config, not in the API database,
    so the catalog reports ``daily_budget_usd=None`` (cap not visible here)
    and says so — the gateway still enforces it on every call."""

    engagement_id: str
    window_hours: int
    total_cost_usd: float | None
    priced_call_count: int
    unpriced_call_count: int
    fallback_call_count: int
    daily_budget_usd: float | None
    by_model: list[dict[str, object]]


@dataclass(frozen=True)
class AskAnswer:
    """An "Ask the engagement" answer. The numbers in ``rows`` were computed
    by the deterministic SQL in ``sql`` — never generated by a model. The
    model only verbalises them (``verbaliser_alias``), and the verbalisation
    is a fixed template when no live LLM is available, so the answer never
    claims a model wrote words it did not. ``citations`` are the source
    rows/ids the numbers came from."""

    question: str
    routed: bool
    template_key: str | None
    template_name: str | None
    sql: str | None
    columns: list[str]
    rows: list[dict[str, object]]
    row_count: int
    verbalisation: str
    verbaliser_alias: str
    model_verbalised: bool
    citations: list[dict[str, object]]
    asset_id: str | None = None


@dataclass(frozen=True)
class TimeTravelSnapshot:
    """The state of the engagement's governed evidence as of ``as_of``:
    every asset with the version that was effective then, plus counts by
    type. Reconstructed from versions + the hash chain only — no live
    table is read, so the answer is what the catalog *knew then*, not
    what it knows now."""

    engagement_id: str
    as_of: datetime
    assets: list[dict[str, object]]
    counts_by_type: dict[str, int]
    chain_intact: bool
