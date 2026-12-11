"""Adapter ports for the Knowledge Graph context.

``TransactionSource`` is the one thing this context needs from ``risk``: a way to read transactions
that carry a vendor name, to resolve into graph entities. Its own minimal protocol, not a shared
import — the same ``ChunkLookup``/``AuditTrailRecorder``/``ChunkTextSource`` convention every prior
cross-context read in this codebase establishes.

``EntityCandidateRepository`` and ``GraphStore`` are this context's own concerns — the first is the
Postgres "bridge" table pair this context owns (``kg.entity_candidates``,
``kg.entity_resolution_map``), the second is Neo4j itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from auditmind_api.kg.domain.entities import (
    GraphData,
    NodeLineage,
    VendorEntity,
    VendorNetwork,
    VendorTestRecord,
    VendorTransactionEdge,
)


@dataclass(frozen=True)
class TransactionForResolution:
    """The minimal shape this context needs from a transaction it does not own — an id to key the
    resulting candidate by, and just enough to resolve + graph a vendor relationship. Deliberately
    not ``risk``'s own ``Transaction`` entity — a bounded context never imports another's domain
    model."""

    transaction_id: str
    vendor_name: str
    amount: Decimal
    currency: str
    transaction_date: date
    # Vendor master-data attributes carried on the transaction's raw payload —
    # the source the resolution run writes onto the Neo4j Vendor node (the
    # bank account as its last four digits only; a full account number is PII
    # that never belongs in the graph).
    bank_account: str | None = None
    created_by: str | None = None
    approved_by: str | None = None
    created_date: date | None = None


class TransactionSource(Protocol):
    async def list_transactions_with_vendor(
        self, *, engagement_id: str
    ) -> list[TransactionForResolution]: ...


class EntityCandidateRepository(Protocol):
    async def find_existing_vendor_id(
        self, *, engagement_id: str, normalized_name: str
    ) -> str | None:
        """The stable ``neo4j_entity_id`` a prior resolution run already assigned to this
        normalized name within this engagement, if any — so re-running resolution reuses the same
        vendor identity instead of minting a new one every time."""
        ...

    async def record_candidate_and_resolution(
        self,
        *,
        engagement_id: str,
        source_transaction_id: str,
        raw_name: str,
        normalized_name: str,
        neo4j_entity_id: str,
    ) -> bool:
        """Idempotent: a candidate already recorded for this exact transaction is a no-op. Returns
        whether a new candidate was actually recorded (for the caller's own "how many did this run
        resolve" count) — the Neo4j write this accompanies is idempotent regardless either way
        (see ``GraphStore.merge_vendor_and_transaction``), so this return value is purely
        informational, never a precondition for whether the graph gets written."""
        ...


class GraphStore(Protocol):
    async def ensure_constraints(self) -> None:
        """Idempotent schema setup — Neo4j's closest equivalent to Alembic's ``upgrade head``.
        Deliberately not run at process startup (unlike Postgres migrations): this codebase's
        ``/healthz`` is documented to never check downstream dependencies, and blocking API
        startup on Neo4j being reachable would be exactly that check in disguise. Called instead
        from ``KnowledgeGraphService.resolve_vendors``, once per call, the same lazy-setup
        discipline the BGE-M3 model load already established elsewhere in this codebase."""
        ...

    async def merge_vendor_and_transaction(
        self,
        *,
        engagement_id: str,
        vendor_id: str,
        vendor_name: str,
        normalized_name: str,
        transaction_id: str,
        amount: Decimal,
        currency: str,
        transaction_date: date,
        bank_account_last4: str | None = None,
        created_by: str | None = None,
        approved_by: str | None = None,
        created_date: date | None = None,
    ) -> None:
        """Upserts a Vendor node, a Transaction node, and a PAID edge between them — safe to call
        repeatedly with the same arguments (Cypher ``MERGE``, not ``CREATE``). The vendor
        master-data attributes are written onto the Vendor node (first-seen wins for a
        vendor merged from several transactions); ``bank_account_last4`` is the last four
        digits only — a full account number must never be passed here."""
        ...

    async def list_vendors(self, *, engagement_id: str) -> list[VendorEntity]: ...

    async def list_vendor_transactions(self, *, engagement_id: str) -> list[VendorTransactionEdge]:
        """Every PAID edge in the engagement — one row per (vendor, transaction) pair,
        the raw material the animated graph draws. One Cypher query, not one per
        vendor: the graph endpoint must stay fast on the sample data's 169
        transactions, and N+1 vendor lookups would not."""
        ...

    async def get_vendor_network(
        self, *, engagement_id: str, vendor_id: str
    ) -> VendorNetwork | None: ...


class GraphDataSource(Protocol):
    """The Postgres half of the knowledge graph — everything that does not live in
    Neo4j: documents, findings, the citation edges between them, anomaly severities,
    and the bridge-table vendor/transaction pairs the graph falls back to when Neo4j
    is unreachable. Reads other contexts' tables through parameterised raw SQL, the
    same boundary the catalog's ``PostgresCatalogSource`` already uses — never
    another context's ORM model, never another context's domain entity."""

    async def load_graph_data(self, *, engagement_id: str) -> GraphData:
        """One coordinated read of the engagement's documents, findings, citation
        edges, per-transaction worst anomaly severity, and fallback vendor pairs.
        The fallback pairs are always loaded alongside (one cheap join) so a Neo4j
        outage mid-request still has something real to draw — the service decides
        which half to use, this adapter never does."""
        ...

    async def node_lineage(
        self, *, engagement_id: str, node_type: str, node_id: str
    ) -> NodeLineage | None:
        """One node's lineage chain, computed from live rows — or None when no such
        node exists in this engagement (the service turns that into a 404, so a
        caller guessing another engagement's id learns nothing)."""
        ...


class VendorAttributeSource(Protocol):
    """The vendor master-data attributes the graph tests need — bank account,
    creator, approver, creation date, first/last payment — read from
    ``risk.transactions``' raw payloads through parameterised raw SQL (the
    same boundary ``TransactionSource`` already uses). The Neo4j Vendor node
    does not carry these attributes yet: resolution stores the vendor
    identity and the PAID edges, not the master-data fields, so the tests
    read them from the same transaction records the graph was built from.
    A future step is persisting them as node properties at resolve time; until
    then this port is the honest source, and the test results say so."""

    async def list_vendor_attributes(self, *, engagement_id: str) -> list[VendorTestRecord]: ...


class GraphTestFindingRecorder(Protocol):
    """The one thing the graph tests need from ``reporting``: turning a citable
    exception into a draft finding, with the graph path inside the finding's
    description so the finding itself shows it. Its own minimal protocol, not
    a shared import — the same boundary ``ChunkLookup`` establishes in the
    other direction. The finding is always a ``draft``: a graph-test exception
    is evidence for a human to confirm, never a confirmed finding by itself."""

    async def create_finding(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
    ) -> str:
        """Creates the draft finding and returns its id."""
        ...


class GraphTestAuditRecorder(Protocol):
    """The one thing the graph tests need from ``audit_trail``: a way to
    record that a test run happened, with its verdicts. Its own minimal
    protocol, not a shared import — the same boundary ``ChunkLookup``
    establishes in the other direction. The subject is the run itself, keyed
    by the engagement (``subject_id`` is the engagement id, the only UUID
    the run has)."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None: ...
