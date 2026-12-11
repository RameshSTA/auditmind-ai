"""Catalog domain entities.

A *dataset* here is not a new table: it is one of the real tables the product already
writes — ``ingestion.documents``, ``risk.transactions``, ``reporting.findings`` — seen
through a catalog lens (schema, sample rows, profiling, ownership, tags, lineage).
``DatasetMetadata`` is the only catalog-owned state: the human curation (owner /
description / tags) layered on top of a dataset, persisted in
``catalog.dataset_metadata``. Nothing in this module touches SQL or HTTP.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# The datasets the catalog exposes, in display order. Keys are stable API identifiers —
# adding a dataset means adding its definition in ``infrastructure/repository.py``.
DATASET_KEYS: tuple[str, ...] = ("documents", "transactions", "findings")


@dataclass(frozen=True)
class DatasetColumn:
    """One column of a dataset's schema, with the plain-language meaning an auditor
    needs — column names alone (``raw_payload``) do not explain themselves."""

    name: str
    type: str
    description: str


@dataclass(frozen=True)
class DatasetMetadata:
    """Human curation for one dataset in one engagement."""

    id: str
    engagement_id: str
    dataset_key: str
    owner: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    updated_at: datetime | None = None


@dataclass(frozen=True)
class Dataset:
    """A dataset as the catalog lists it: live row count from the real table plus its
    curation, if any."""

    key: str
    name: str
    kind: str
    row_count: int
    owner: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DatasetDetail:
    """Full dataset view: schema, a real sample of rows, and a status breakdown —
    all read from the live table, never invented."""

    dataset: Dataset
    columns: list[DatasetColumn]
    sample_rows: list[dict[str, object]]
    status_breakdown: dict[str, int]


@dataclass(frozen=True)
class LineageNode:
    id: str
    type: str
    label: str
    count: int


@dataclass(frozen=True)
class LineageEdge:
    source: str
    target: str
    label: str
    count: int


@dataclass(frozen=True)
class LineageGraph:
    """Engagement-level lineage, computed from the real edges that already exist:
    document → chunk (ingestion), chunk → finding (``reporting.finding_evidence``),
    transaction → anomaly (``risk.anomalies.transaction_id``), chunk → embedding
    (``retrieval.chunk_embeddings``). Counts are the live row counts, so the graph
    cannot claim an edge the database does not have."""

    nodes: list[LineageNode]
    edges: list[LineageEdge]
