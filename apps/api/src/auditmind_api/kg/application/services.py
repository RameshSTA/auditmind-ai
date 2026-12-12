"""Application service for the Knowledge Graph context. No SQL, no Cypher, no HTTP — only
coordination of ports, the same pattern every prior context's service established."""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import structlog

from auditmind_api.kg.application.graph_tests import (
    GRAPH_TEST_DEFINITIONS,
    load_employee_roster,
    run_graph_tests,
)
from auditmind_api.kg.domain.entities import (
    GRAPH_MAX_NODES,
    GRAPH_NODE_TYPES,
    EmployeeTestRecord,
    GraphData,
    GraphEdge,
    GraphNode,
    GraphTestException,
    GraphTestResult,
    KnowledgeGraph,
    NodeLineage,
    VendorEntity,
    VendorNetwork,
    VendorTestRecord,
    VendorTransactionEdge,
    normalize_vendor_name,
)
from auditmind_api.kg.domain.ports import (
    EntityCandidateRepository,
    GraphDataSource,
    GraphStore,
    GraphTestAuditRecorder,
    GraphTestFindingRecorder,
    TransactionForResolution,
    TransactionSource,
    VendorAttributeSource,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

logger = structlog.get_logger(__name__)

# Severity ranks — the same low < medium < high < critical order the risk context
# already uses everywhere else; here it turns "worst anomaly on this vendor" into
# one comparable number instead of a string comparison.
_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_RANK_SEVERITY = {rank: name for name, rank in _SEVERITY_RANK.items()}

# In-memory graph cache: one entry per (engagement, limit, types), 60 seconds.
# The graph is a read model over data that changes only when someone imports,
# resolves, or authors — and `resolve_vendors` invalidates it explicitly — so a
# short TTL is a freshness/performance trade the frontend can see: the payload
# carries no "cached" flag because a 60-second-old graph is still the live data
# for every practical purpose, and the TTL is documented in
# docs/engineering/KNOWLEDGE_GRAPH.md rather than hidden.
_GRAPH_CACHE_TTL = timedelta(seconds=60)
_GRAPH_CACHE: dict[tuple[str, int, tuple[str, ...]], tuple[datetime, KnowledgeGraph]] = {}


def invalidate_graph_cache(engagement_id: str) -> None:
    """Drops every cached graph for one engagement — called after any write that
    changes what the graph shows (today: vendor resolution)."""
    for key in [k for k in _GRAPH_CACHE if k[0] == engagement_id]:
        del _GRAPH_CACHE[key]


class KnowledgeGraphService:
    def __init__(
        self,
        transaction_source: TransactionSource,
        candidate_repository: EntityCandidateRepository,
        graph_store: GraphStore,
        graph_data_source: GraphDataSource | None = None,
        vendor_attribute_source: VendorAttributeSource | None = None,
        finding_recorder: GraphTestFindingRecorder | None = None,
        audit_recorder: GraphTestAuditRecorder | None = None,
    ) -> None:
        self._transaction_source = transaction_source
        self._candidate_repository = candidate_repository
        self._graph_store = graph_store
        # Optional only so the pre-graph unit tests keep constructing this service
        # with three arguments — the FastAPI dependency always passes a real source,
        # and the graph methods refuse to run without one rather than silently
        # returning an empty graph.
        self._graph_data_source = graph_data_source
        # Likewise optional: the graph-test methods degrade to no-data results
        # without an attribute source, and refuse to create findings without a
        # recorder, rather than failing at construction. Without an audit
        # recorder a test run simply is not written to the trail.
        self._vendor_attribute_source = vendor_attribute_source
        self._finding_recorder = finding_recorder
        self._audit_recorder = audit_recorder

    @staticmethod
    def list_graph_tests() -> list[dict[str, str]]:
        """The three pre-built graph tests — id, name, and what each one checks
        and needs. Static metadata: the run itself is ``run_graph_tests``."""
        return [
            {
                "test_id": definition["test_id"],
                "name": definition["name"],
                "description": definition["description"],
            }
            for definition in GRAPH_TEST_DEFINITIONS
        ]

    async def run_graph_tests(
        self,
        *,
        engagement_id: str,
        employees: list[EmployeeTestRecord] | None = None,
        create_findings: bool = False,
        created_by: str | None = None,
    ) -> list[GraphTestResult]:
        """Runs the three pre-built graph tests (see ``graph_tests.py``).

        Vendor identities come from the graph store — Neo4j when it answers,
        the Postgres bridge tables when it does not — and the result says
        which (``graph_source``), the same honest-labelling rule
        ``get_graph`` follows. Vendor *attributes* (creator, approver,
        creation date) come from the Neo4j Vendor node's own properties
        where resolution has written them, falling back to the transaction
        payloads; the bank account is the one exception — only its last four
        digits live on the node, so test (a) still matches the full account
        from the payload.

        ``employees`` is the roster test (a) matches against — when ``None``
        the demo roster is used; pass an explicit empty list to run with no
        roster. With ``create_findings``, every exception becomes a draft
        finding (graph path inside the description) and the exception carries
        its ``finding_id``; without it, exceptions carry the suggested finding
        text for the caller to create. A finding is always a draft — a
        graph-test exception is evidence for a human to confirm, never a
        confirmed finding by itself."""
        if create_findings and created_by is None:
            raise ValidationError(
                "Creating findings from graph-test exceptions requires a creator."
            )
        if create_findings and self._finding_recorder is None:
            raise ValidationError(
                "The finding recorder is not configured for this service, so "
                "graph-test exceptions cannot be turned into findings."
            )
        if employees is None:
            employees = load_employee_roster()
        try:
            # The vendor list is read here (not just probed) so the tests can
            # take the master-data attributes from the Neo4j Vendor nodes'
            # own properties, where resolution has written them.
            vendors = await self._graph_store.list_vendors(engagement_id=engagement_id)
            graph_source = "neo4j"
        except Exception:
            logger.warning(
                "graph_tests_neo4j_unavailable",
                engagement_id=engagement_id,
            )
            graph_source = "postgres-fallback"
            vendors = []
        if self._vendor_attribute_source is None:
            raw_results = run_graph_tests(
                [],
                employees,
                population_end=None,
                graph_source=graph_source,
            )
            results = [
                GraphTestResult(
                    test_id=result.test_id,
                    name=result.name,
                    description=result.description,
                    verdict="no_data",
                    exceptions=(),
                    evaluated_vendor_count=0,
                    graph_source=graph_source,
                    notes=(
                        "Vendor attribute source is not configured for this "
                        "service, so the tests cannot read vendor data."
                    ),
                )
                for result in raw_results
            ]
        else:
            vendor_records = await self._vendor_attribute_source.list_vendor_attributes(
                engagement_id=engagement_id
            )
            if vendors:
                # The node is the source of truth for the master-data
                # attributes it carries: creator, approver and creation date
                # come from the Vendor node when present, with the payload
                # value as fallback. The bank account is deliberately NOT
                # overridden — the node holds only its last four digits, and
                # test (a) matches the full account from the payload.
                node_by_id = {vendor.id: vendor for vendor in vendors}
                merged: list[VendorTestRecord] = []
                for record in vendor_records:
                    node = node_by_id.get(record.vendor_id)
                    if node is None:
                        merged.append(record)
                    else:
                        merged.append(
                            replace(
                                record,
                                created_by=node.created_by or record.created_by,
                                approved_by=node.approved_by or record.approved_by,
                                created_date=node.created_date or record.created_date,
                            )
                        )
                vendor_records = merged
            population_end = None
            for record in vendor_records:
                if record.last_payment_date is not None and (
                    population_end is None or record.last_payment_date > population_end
                ):
                    population_end = record.last_payment_date
            results = list(
                run_graph_tests(
                    vendor_records,
                    employees,
                    population_end=population_end,
                    graph_source=graph_source,
                )
            )
        findings_created = 0
        if create_findings:
            assert self._finding_recorder is not None and created_by is not None
            linked = await self._create_findings_for_exceptions(
                results, engagement_id=engagement_id, created_by=created_by
            )
            findings_created = sum(len(result.exceptions) for result in linked)
            results = linked
        if self._audit_recorder is not None and created_by is not None:
            await self._audit_recorder.record(
                engagement_id=engagement_id,
                actor_id=created_by,
                action="kg.graph_tests_run",
                subject_type="graph_test_run",
                subject_id=engagement_id,
                before_state=None,
                after_state={
                    "graph_source": graph_source,
                    "verdicts": {result.test_id: result.verdict for result in results},
                    "exception_count": sum(len(result.exceptions) for result in results),
                    "findings_created": findings_created,
                },
            )
        return list(results)

    async def _create_findings_for_exceptions(
        self,
        results: list[GraphTestResult],
        *,
        engagement_id: str,
        created_by: str,
    ) -> list[GraphTestResult]:
        """Turns every graph-test exception into a draft finding (graph path
        inside the description) and returns the results with ``finding_id``
        attached to each exception."""
        assert self._finding_recorder is not None
        linked: list[GraphTestResult] = []
        for result in results:
            exceptions: list[GraphTestException] = []
            for exception in result.exceptions:
                description = (
                    f"{exception.path}\n\n"
                    f"Knowledge-graph test `{exception.test_id}` "
                    f"({result.name}), run against the {result.graph_source} graph. "
                    "Evidence: "
                    + ", ".join(
                        f"{key}={value}"
                        for key, value in exception.evidence.items()
                        if value is not None
                    )
                    + ". This finding is a draft — confirm it only after "
                    "reviewing the cited evidence."
                )
                finding_id = await self._finding_recorder.create_finding(
                    engagement_id=engagement_id,
                    title=f"Graph test: {result.name} — {exception.vendor_name}",
                    description=description,
                    severity=exception.severity,
                    created_by=created_by,
                )
                exceptions.append(
                    GraphTestException(
                        test_id=exception.test_id,
                        vendor_id=exception.vendor_id,
                        vendor_name=exception.vendor_name,
                        path=exception.path,
                        severity=exception.severity,
                        evidence=exception.evidence,
                        finding_id=finding_id,
                    )
                )
            linked.append(
                GraphTestResult(
                    test_id=result.test_id,
                    name=result.name,
                    description=result.description,
                    verdict=result.verdict,
                    exceptions=tuple(exceptions),
                    evaluated_vendor_count=result.evaluated_vendor_count,
                    graph_source=result.graph_source,
                    notes=result.notes,
                )
            )
        return linked

    async def resolve_vendors(self, *, engagement_id: str) -> int:
        """Reads every transaction with a vendor name, groups by normalized name so every raw
        spelling variant of the same vendor resolves to one stable graph identity, and upserts the
        result into both the Postgres bridge tables and Neo4j.

        Idempotent and self-healing by design, not just by accident: safe to call repeatedly on
        the same engagement (e.g. after importing more transactions) because (1) a previously-
        resolved vendor name is looked up and reused, never re-minted, and (2) every Neo4j write is
        a ``MERGE``, so even a transaction whose Postgres candidate row already exists still gets
        its graph edge re-asserted — a partial failure in an earlier run (Postgres written, Neo4j
        write dropped, or vice versa) is corrected by simply running this again, not by a separate
        repair path. Returns the number of newly recorded candidates this run (informational only,
        see ``EntityCandidateRepository.record_candidate_and_resolution``'s docstring).
        """
        await self._graph_store.ensure_constraints()

        transactions = await self._transaction_source.list_transactions_with_vendor(
            engagement_id=engagement_id
        )

        groups: dict[str, list[TransactionForResolution]] = defaultdict(list)
        for txn in transactions:
            groups[normalize_vendor_name(txn.vendor_name)].append(txn)

        newly_recorded_count = 0
        for normalized_name, group in groups.items():
            vendor_id = await self._candidate_repository.find_existing_vendor_id(
                engagement_id=engagement_id, normalized_name=normalized_name
            )
            if vendor_id is None:
                vendor_id = str(uuid.uuid4())

            # The first transaction's raw spelling becomes the vendor's display name — arbitrary
            # but deterministic (group order follows `transactions`' own order), and re-running
            # resolution never changes an already-chosen display name since `vendor_id` is reused.
            vendor_name = group[0].vendor_name

            for txn in group:
                recorded = await self._candidate_repository.record_candidate_and_resolution(
                    engagement_id=engagement_id,
                    source_transaction_id=txn.transaction_id,
                    raw_name=txn.vendor_name,
                    normalized_name=normalized_name,
                    neo4j_entity_id=vendor_id,
                )
                if recorded:
                    newly_recorded_count += 1

                await self._graph_store.merge_vendor_and_transaction(
                    engagement_id=engagement_id,
                    vendor_id=vendor_id,
                    vendor_name=vendor_name,
                    normalized_name=normalized_name,
                    transaction_id=txn.transaction_id,
                    amount=txn.amount,
                    currency=txn.currency,
                    transaction_date=txn.transaction_date,
                    # Vendor master-data attributes land on the Neo4j Vendor node so the
                    # graph tests read them from node properties, not payloads. Only
                    # the last four digits of a bank account ever reach the graph.
                    bank_account_last4=(
                        txn.bank_account.strip()[-4:]
                        if txn.bank_account and txn.bank_account.strip()
                        else None
                    ),
                    created_by=txn.created_by,
                    approved_by=txn.approved_by,
                    created_date=txn.created_date,
                )

        invalidate_graph_cache(engagement_id)
        return newly_recorded_count

    async def get_graph(
        self,
        *,
        engagement_id: str,
        limit: int = GRAPH_MAX_NODES,
        types: frozenset[str] | None = None,
    ) -> KnowledgeGraph:
        """The engagement knowledge graph as nodes + edges — vendors and transactions
        from the Neo4j graph store, documents and findings (plus the citation edges
        between them) from Postgres, risk from real severities. Never an invented
        node: every node id is a real document, vendor, transaction, or finding id
        from one of those two sources.

        Capped at ``limit`` (hard ceiling ``GRAPH_MAX_NODES``) — vendors, findings
        and documents are kept first, transactions fill the rest by amount, so the
        cap cuts the same nodes every time for the same data. Cached 60 seconds per
        (engagement, limit, types); ``resolve_vendors`` invalidates it.

        When Neo4j is unreachable the vendor/transaction half falls back to the
        Postgres bridge tables (``kg.entity_candidates`` + ``entity_resolution_map``)
        and the payload says so in ``source`` — the graph degrades to real Postgres
        data, never to a placeholder, and never silently."""
        if self._graph_data_source is None:
            raise RuntimeError("KnowledgeGraphService was constructed without a GraphDataSource.")
        if not 1 <= limit <= GRAPH_MAX_NODES:
            raise ValidationError(f"limit must be between 1 and {GRAPH_MAX_NODES}.")
        wanted = frozenset(types) if types is not None else frozenset(GRAPH_NODE_TYPES)
        unknown = wanted - frozenset(GRAPH_NODE_TYPES)
        if unknown:
            raise ValidationError(f"Unknown node type(s): {', '.join(sorted(unknown))}.")

        cache_key = (engagement_id, limit, tuple(sorted(wanted)))
        cached = _GRAPH_CACHE.get(cache_key)
        if cached is not None and datetime.now(UTC) - cached[0] < _GRAPH_CACHE_TTL:
            return cached[1]

        data = await self._graph_data_source.load_graph_data(engagement_id=engagement_id)
        try:
            pairs = await self._graph_store.list_vendor_transactions(engagement_id=engagement_id)
            source = "neo4j"
        except Exception:
            # Neo4j down (or its driver misconfigured) is a degraded read, not a
            # failed request: the bridge tables hold the same pairs, with the same
            # stable vendor ids, so the graph still draws — and says so.
            logger.warning(
                "knowledge_graph_neo4j_unavailable",
                engagement_id=engagement_id,
            )
            pairs = data.fallback_pairs
            source = "postgres-fallback"

        graph = self._assemble_graph(data, pairs, wanted, limit)
        graph = KnowledgeGraph(
            nodes=graph.nodes,
            edges=graph.edges,
            source=source,
            truncated=graph.truncated,
            total_nodes=graph.total_nodes,
        )
        _GRAPH_CACHE[cache_key] = (datetime.now(UTC), graph)
        return graph

    def _assemble_graph(
        self,
        data: GraphData,
        pairs: list[VendorTransactionEdge],
        wanted: frozenset[str],
        limit: int,
    ) -> KnowledgeGraph:
        vendors: dict[str, dict[str, object]] = {}
        transactions: dict[str, GraphNode] = {}
        edges: list[GraphEdge] = []
        for pair in pairs:
            entry = vendors.setdefault(
                pair.vendor_id,
                {"name": pair.vendor_name, "transaction_ids": set(), "amounts": []},
            )
            tx_ids = entry["transaction_ids"]
            assert isinstance(tx_ids, set)
            tx_ids.add(pair.transaction_id)
            amounts = entry["amounts"]
            assert isinstance(amounts, list)
            amounts.append(pair.amount)
            transactions[pair.transaction_id] = GraphNode(
                id=pair.transaction_id,
                type="transaction",
                label=f"{pair.amount} {pair.currency}",
                risk=data.transaction_severity.get(pair.transaction_id),
                detail={
                    "vendor": pair.vendor_name,
                    "date": pair.transaction_date.isoformat(),
                    "currency": pair.currency,
                },
            )
            edges.append(
                GraphEdge(
                    source=pair.transaction_id,
                    target=pair.vendor_id,
                    label="paid",
                    weight=1,
                )
            )

        vendor_nodes: list[GraphNode] = []
        for vendor_id, entry in vendors.items():
            tx_ids = entry["transaction_ids"]
            assert isinstance(tx_ids, set)
            worst = max(
                (_SEVERITY_RANK.get(data.transaction_severity.get(tid, ""), 0) for tid in tx_ids),
                default=0,
            )
            vendor_nodes.append(
                GraphNode(
                    id=vendor_id,
                    type="vendor",
                    label=str(entry["name"]),
                    risk=_RANK_SEVERITY.get(worst),
                    detail={"transaction_count": str(len(tx_ids))},
                )
            )

        finding_by_id = {f.id: f for f in data.findings}
        finding_nodes = [
            GraphNode(
                id=f.id,
                type="finding",
                label=f.title,
                risk=f.severity,
                detail={"status": f.status},
            )
            for f in data.findings
        ]
        finding_severity = {f.id: f.severity for f in data.findings}

        document_nodes = [
            GraphNode(
                id=d.id,
                type="document",
                label=d.filename,
                risk=self._worst_finding_severity(data, d.id, finding_severity),
                detail={"status": d.status},
            )
            for d in data.documents
        ]
        document_ids = {d.id for d in data.documents}
        for link in data.links:
            if link.document_id in document_ids and link.finding_id in finding_by_id:
                edges.append(
                    GraphEdge(
                        source=link.document_id,
                        target=link.finding_id,
                        label="cited by",
                        weight=link.chunk_count,
                    )
                )

        # Deterministic cap order: vendors (most transactions first), findings
        # (most severe first), documents (filename), transactions (amount first).
        amount_by_tx = {p.transaction_id: p.amount for p in pairs}
        ordered: list[GraphNode] = []
        ordered.extend(
            sorted(
                vendor_nodes,
                key=lambda n: (-int(n.detail.get("transaction_count", "0")), n.id),
            )
        )
        ordered.extend(
            sorted(
                finding_nodes,
                key=lambda n: (-_SEVERITY_RANK.get(n.risk or "", 0), n.id),
            )
        )
        ordered.extend(sorted(document_nodes, key=lambda n: (n.label, n.id)))
        ordered.extend(
            sorted(
                transactions.values(),
                key=lambda n: (-amount_by_tx.get(n.id, 0), n.id),
            )
        )
        total_nodes = len(ordered)
        kept = ordered[:limit]
        kept_ids = {n.id for n in kept}
        kept_edges = [e for e in edges if e.source in kept_ids and e.target in kept_ids]
        # The type filter drops whole node kinds (and their dangling edges) after
        # the cap, so a filtered view never shows an edge to a hidden node.
        nodes = [n for n in kept if n.type in wanted]
        node_ids = {n.id for n in nodes}
        edges = [e for e in kept_edges if e.source in node_ids and e.target in node_ids]
        return KnowledgeGraph(
            nodes=nodes,
            edges=edges,
            source="neo4j",
            truncated=total_nodes > limit,
            total_nodes=total_nodes,
        )

    @staticmethod
    def _worst_finding_severity(
        data: GraphData, document_id: str, finding_severity: dict[str, str]
    ) -> str | None:
        worst = max(
            (
                _SEVERITY_RANK.get(finding_severity.get(link.finding_id, ""), 0)
                for link in data.links
                if link.document_id == document_id
            ),
            default=0,
        )
        return _RANK_SEVERITY.get(worst)

    async def get_node_lineage(
        self, *, engagement_id: str, node_type: str, node_id: str
    ) -> NodeLineage:
        """One node's lineage chain (document → chunk → embedding → finding → report,
        or the equivalent real chain for the other types). An unknown type is a 400;
        a node that doesn't exist in this engagement is a 404 — indistinguishable
        from one that belongs to another engagement."""
        if self._graph_data_source is None:
            raise RuntimeError("KnowledgeGraphService was constructed without a GraphDataSource.")
        if node_type not in GRAPH_NODE_TYPES:
            raise ValidationError(f"Unknown node type: {node_type}.")
        lineage = await self._graph_data_source.node_lineage(
            engagement_id=engagement_id, node_type=node_type, node_id=node_id
        )
        if lineage is None:
            raise NotFoundError(f"{node_type} {node_id} not found.")
        return lineage

    async def list_vendors(self, *, engagement_id: str) -> list[VendorEntity]:
        return await self._graph_store.list_vendors(engagement_id=engagement_id)

    async def get_vendor_network(self, *, engagement_id: str, vendor_id: str) -> VendorNetwork:
        network = await self._graph_store.get_vendor_network(
            engagement_id=engagement_id, vendor_id=vendor_id
        )
        if network is None:
            # Deliberately the same message shape whether the vendor id doesn't exist at all or
            # belongs to another engagement — the two must be indistinguishable to the caller,
            # the same "not found, not forbidden" behavior Postgres RLS produces elsewhere in this
            # codebase (see neo4j_graph_store.py's module docstring).
            raise NotFoundError(f"Vendor {vendor_id} not found.")
        return network
