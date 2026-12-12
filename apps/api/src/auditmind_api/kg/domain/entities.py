"""Domain entities for the Knowledge Graph context.

Plain, framework-free dataclasses — the same convention every prior context established. Vendor
identity here is scoped to resolution from ``risk.transactions``' structured ``vendor_name``
field, not free-text NLP extraction from document chunks (see the migration's docstring for why).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal


def normalize_vendor_name(raw_name: str) -> str:
    """Trimmed, Unicode-normalized (NFKC), case-folded — normalized exact-match, not fuzzy/edit-
    distance matching. The same "normalized exact-match only" scope the duplicate-payment check
    draws elsewhere (a genuine fuzzy-string library is a reasonable future addition, not required
    to catch the common case: the same vendor spelled identically but for case/whitespace across
    ERP records). Deliberately re-implemented here rather than imported from
    ``risk.application.rules._vendor_name`` — bounded contexts don't import each other's internals,
    and this is domain logic each context owns independently, not shared data.
    """
    return unicodedata.normalize("NFKC", raw_name).strip().casefold()


@dataclass(frozen=True)
class VendorTestRecord:
    """One vendor, as the graph tests see it — identity from the graph,
    attributes from the Neo4j Vendor node's own properties where the node
    carries them (creator, approver, creation date), falling back to the
    vendor's transactions' raw payloads. The bank account is the one
    exception: only its last four digits live on the node, because a full
    account number is PII that never belongs in the graph; test (a) still
    matches the full account from the transaction payload."""

    vendor_id: str
    vendor_name: str
    bank_account: str | None = None
    created_by: str | None = None
    approved_by: str | None = None
    created_date: date | None = None
    first_payment_date: date | None = None
    first_payment_amount: Decimal | None = None
    first_payment_transaction_id: str | None = None
    last_payment_date: date | None = None
    payment_count: int = 0


@dataclass(frozen=True)
class EmployeeTestRecord:
    name: str
    bank_account: str


@dataclass(frozen=True)
class VendorTransactionSummary:
    """One transaction in a vendor's network — the detail view's line items."""

    transaction_id: str
    amount: Decimal
    currency: str
    transaction_date: date


@dataclass(frozen=True)
class VendorEntity:
    """A resolved vendor node — one row per canonical vendor identity, after merging every raw
    name variant that normalized to the same string. ``id`` is the stable ``neo4j_entity_id``
    (``kg.entity_resolution_map.neo4j_entity_id``), not a Postgres primary key; this context's
    read model is the graph, not the Postgres staging tables."""

    id: str
    engagement_id: str
    name: str
    normalized_name: str
    transaction_count: int
    # Grouped by currency rather than a single summed total — collapsing different currencies into
    # one number would silently produce a meaningless figure, not just an imprecise one.
    total_amount_by_currency: dict[str, Decimal] = field(default_factory=dict)
    # Vendor master-data attributes, stored on the Neo4j node at resolution
    # time. Only the last four digits of the bank account live here — a full
    # account number is PII that never belongs in the graph; the full account
    # stays in the transaction payload, which is where test (a) reads it from.
    bank_account_last4: str | None = None
    created_by: str | None = None
    approved_by: str | None = None
    created_date: date | None = None


@dataclass(frozen=True)
class VendorNetwork:
    """A vendor plus every transaction paid to it — the "vendor 360" view the fraud-investigation
    persona needs (US: "show me everything related to this vendor")."""

    vendor: VendorEntity
    transactions: list[VendorTransactionSummary]


@dataclass(frozen=True)
class GraphTestException:
    """One citable exception: the vendor, the human-readable graph path, the
    evidence behind it, and the finding the run can create from it."""

    test_id: str
    vendor_id: str
    vendor_name: str
    path: str
    severity: str
    evidence: dict[str, object] = field(default_factory=dict)
    finding_id: str | None = None


@dataclass(frozen=True)
class GraphTestResult:
    test_id: str
    name: str
    description: str
    verdict: str
    exceptions: tuple[GraphTestException, ...] = ()
    evaluated_vendor_count: int = 0
    graph_source: str = "postgres-fallback"
    notes: str = ""


# ---------------------------------------------------------------------------
# Knowledge graph (the animated network view) — nodes + edges JSON.
# ---------------------------------------------------------------------------

GraphNodeType = Literal["document", "vendor", "transaction", "finding"]

# Node types the graph endpoint accepts, in display order.
GRAPH_NODE_TYPES: tuple[str, ...] = ("document", "vendor", "transaction", "finding")

# Hard cap: no single graph response ever carries more than this many nodes.
# The frontend says so plainly when it truncates ("Showing 200 of 342 nodes").
GRAPH_MAX_NODES = 200


@dataclass(frozen=True)
class VendorTransactionEdge:
    """One PAID edge's worth of data — a transaction and the vendor it was paid to.
    The same shape whether it came out of Neo4j (the primary read model) or out of
    the Postgres bridge tables (the fallback when Neo4j is unreachable)."""

    vendor_id: str
    vendor_name: str
    transaction_id: str
    amount: Decimal
    currency: str
    transaction_date: date


@dataclass(frozen=True)
class GraphNode:
    """One node of the engagement knowledge graph. ``risk`` is a severity string
    (low / medium / high / critical) derived from real data — a finding's own
    severity, a transaction's worst anomaly, a vendor's worst transaction anomaly,
    a document's worst citing finding — or None when nothing in the data scores it."""

    id: str
    type: str
    label: str
    risk: str | None = None
    detail: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphEdge:
    """One directed edge. ``weight`` is a real count — 1 for a PAID edge, the number
    of evidence chunks for a document → finding citation — never an invented score."""

    source: str
    target: str
    label: str
    weight: int = 1


@dataclass(frozen=True)
class KnowledgeGraph:
    """The whole engagement graph as one payload. ``source`` says honestly where the
    vendor/transaction half came from — "neo4j", or "postgres-fallback" when Neo4j
    was unreachable and the Postgres bridge tables stood in. ``truncated`` + ``total_nodes``
    say plainly when the cap cut nodes off, so the frontend can say so too."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]
    source: str
    truncated: bool
    total_nodes: int


@dataclass(frozen=True)
class DocumentSummary:
    """The minimal shape the graph needs from a document it does not own."""

    id: str
    filename: str
    status: str


@dataclass(frozen=True)
class FindingSummary:
    """The minimal shape the graph needs from a finding it does not own."""

    id: str
    title: str
    severity: str
    status: str


@dataclass(frozen=True)
class DocumentFindingLink:
    """A real citation edge: this document is cited by this finding, in this many
    evidence chunks — read live from ``reporting.finding_evidence`` via chunks."""

    document_id: str
    finding_id: str
    chunk_count: int


@dataclass(frozen=True)
class GraphData:
    """Everything the graph service needs from Postgres in one bundle, so the
    service makes one coordinated read instead of a query per node type."""

    documents: list[DocumentSummary]
    findings: list[FindingSummary]
    links: list[DocumentFindingLink]
    # transaction id → worst anomaly severity ("low".."critical"); only transactions
    # that actually have an anomaly appear here.
    transaction_severity: dict[str, str]
    # Vendor/transaction pairs from the Postgres bridge tables — only used when
    # Neo4j is unreachable; empty otherwise (the service never consults it when
    # the graph store answered).
    fallback_pairs: list[VendorTransactionEdge]


@dataclass(frozen=True)
class LineageStage:
    """One hop of a node's lineage — a stage with a live count and, where the rows
    are few enough to show, the actual items (id + human label)."""

    key: str
    label: str
    count: int
    items: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class NodeLineage:
    """A single node's lineage chain — document → chunk → embedding → finding →
    report for a document; the equivalent real chain for the other node types
    (vendor → transactions → anomalies; transaction → vendor + anomalies + score;
    finding → evidence documents + reports). Every stage is computed from live
    rows, never invented."""

    node_id: str
    node_type: str
    label: str
    stages: list[LineageStage]
