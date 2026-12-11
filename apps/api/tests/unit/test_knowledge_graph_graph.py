"""Unit tests for the knowledge-graph endpoint service (``get_graph`` /
``get_node_lineage``) — against in-memory fakes, no Neo4j, no Postgres.

Proves: the graph is built only from real ids (no invented nodes), the 200-node
cap truncates deterministically, the type filter drops dangling edges, a Neo4j
outage falls back to the Postgres bridge pairs and says so, the 60-second cache
is actually used (and invalidated by resolution), and lineage 404s/400s
correctly.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from auditmind_api.kg.application.services import (
    KnowledgeGraphService,
    invalidate_graph_cache,
)
from auditmind_api.kg.domain.entities import (
    DocumentFindingLink,
    DocumentSummary,
    FindingSummary,
    GraphData,
    LineageStage,
    NodeLineage,
    VendorEntity,
    VendorNetwork,
    VendorTransactionEdge,
)
from auditmind_api.kg.domain.ports import TransactionForResolution
from auditmind_api.kg.interface.router import parse_graph_params
from auditmind_api.shared.errors import NotFoundError, ValidationError


class FakeTransactionSource:
    def __init__(self, transactions: list[TransactionForResolution] | None = None) -> None:
        self.transactions = transactions or []

    async def list_transactions_with_vendor(
        self, *, engagement_id: str
    ) -> list[TransactionForResolution]:
        return self.transactions


class FakeEntityCandidateRepository:
    async def find_existing_vendor_id(
        self, *, engagement_id: str, normalized_name: str
    ) -> str | None:
        return None

    async def record_candidate_and_resolution(
        self,
        *,
        engagement_id: str,
        source_transaction_id: str,
        raw_name: str,
        normalized_name: str,
        neo4j_entity_id: str,
    ) -> bool:
        return True


class FakeGraphStore:
    def __init__(
        self,
        pairs: list[VendorTransactionEdge] | None = None,
        fail_list: bool = False,
    ) -> None:
        self.pairs = pairs or []
        self.fail_list = fail_list
        self.list_calls = 0
        self.vendors: list[VendorEntity] = []
        self.networks: dict[str, VendorNetwork] = {}

    async def ensure_constraints(self) -> None:
        return None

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
    ) -> None:
        return None

    async def list_vendors(self, *, engagement_id: str) -> list[VendorEntity]:
        return self.vendors

    async def list_vendor_transactions(self, *, engagement_id: str) -> list[VendorTransactionEdge]:
        self.list_calls += 1
        if self.fail_list:
            raise RuntimeError("Neo4j is down in this test.")
        return list(self.pairs)

    async def get_vendor_network(
        self, *, engagement_id: str, vendor_id: str
    ) -> VendorNetwork | None:
        return self.networks.get(vendor_id)


class FakeGraphDataSource:
    def __init__(self, data: GraphData | None = None) -> None:
        self.data = data or GraphData(
            documents=[], findings=[], links=[], transaction_severity={}, fallback_pairs=[]
        )
        self.load_calls = 0
        self.lineage: dict[tuple[str, str], NodeLineage] = {}

    async def load_graph_data(self, *, engagement_id: str) -> GraphData:
        self.load_calls += 1
        return self.data

    async def node_lineage(
        self, *, engagement_id: str, node_type: str, node_id: str
    ) -> NodeLineage | None:
        return self.lineage.get((node_type, node_id))


def _pair(
    vendor_id: str,
    vendor_name: str,
    transaction_id: str,
    amount: str = "100.00",
) -> VendorTransactionEdge:
    return VendorTransactionEdge(
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        transaction_id=transaction_id,
        amount=Decimal(amount),
        currency="USD",
        transaction_date=date(2026, 1, 1),
    )


def _data() -> GraphData:
    pairs = [
        _pair("v1", "Acme Corp", "t1", "100.00"),
        _pair("v1", "Acme Corp", "t2", "2321.70"),
        _pair("v2", "Globex Inc", "t3", "50.00"),
    ]
    return GraphData(
        documents=[
            DocumentSummary(id="d1", filename="invoice-10456.pdf", status="parsed"),
            DocumentSummary(id="d2", filename="bank-statement.pdf", status="parsed"),
        ],
        findings=[
            FindingSummary(id="f1", title="Duplicate payment", severity="high", status="draft"),
            FindingSummary(id="f2", title="Missing approval", severity="low", status="draft"),
        ],
        links=[
            DocumentFindingLink(document_id="d1", finding_id="f1", chunk_count=3),
            DocumentFindingLink(document_id="d2", finding_id="f2", chunk_count=1),
        ],
        transaction_severity={"t1": "medium", "t2": "critical"},
        fallback_pairs=pairs,
    )


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    invalidate_graph_cache("eng-1")
    yield
    invalidate_graph_cache("eng-1")


def _service(
    pairs: list[VendorTransactionEdge] | None = None,
    *,
    fail_list: bool = False,
    data: GraphData | None = None,
) -> tuple[KnowledgeGraphService, FakeGraphStore, FakeGraphDataSource]:
    store = FakeGraphStore(pairs=pairs, fail_list=fail_list)
    source = FakeGraphDataSource(data if data is not None else _data())
    service = KnowledgeGraphService(
        FakeTransactionSource(), FakeEntityCandidateRepository(), store, source
    )
    return service, store, source


async def test_get_graph_builds_nodes_and_edges_from_real_ids_only() -> None:
    service, _, _ = _service(
        pairs=[
            _pair("v1", "Acme Corp", "t1", "100.00"),
            _pair("v1", "Acme Corp", "t2", "2321.70"),
            _pair("v2", "Globex Inc", "t3", "50.00"),
        ]
    )

    graph = await service.get_graph(engagement_id="eng-1")

    assert graph.source == "neo4j"
    assert graph.truncated is False
    assert graph.total_nodes == 9
    node_ids = {n.id for n in graph.nodes}
    # Every node id comes from the fakes — nothing invented.
    assert node_ids == {"v1", "v2", "t1", "t2", "t3", "d1", "d2", "f1", "f2"}
    edges = {(e.source, e.target, e.label) for e in graph.edges}
    assert ("t1", "v1", "paid") in edges
    assert ("t2", "v1", "paid") in edges
    assert ("t3", "v2", "paid") in edges
    assert ("d1", "f1", "cited by") in edges
    assert ("d2", "f2", "cited by") in edges
    cited = next(e for e in graph.edges if e.label == "cited by" and e.source == "d1")
    assert cited.weight == 3  # the real chunk count, not an invented score


async def test_get_graph_derives_risk_from_real_severities() -> None:
    service, _, _ = _service(
        pairs=[
            _pair("v1", "Acme Corp", "t1", "100.00"),
            _pair("v1", "Acme Corp", "t2", "2321.70"),
            _pair("v2", "Globex Inc", "t3", "50.00"),
        ]
    )

    graph = await service.get_graph(engagement_id="eng-1")
    by_id = {n.id: n for n in graph.nodes}

    assert by_id["t2"].risk == "critical"  # its anomaly
    assert by_id["t1"].risk == "medium"
    assert by_id["t3"].risk is None  # no anomaly on record
    assert by_id["v1"].risk == "critical"  # worst of its transactions
    assert by_id["v2"].risk is None
    assert by_id["f1"].risk == "high"  # its own severity
    assert by_id["d1"].risk == "high"  # worst finding citing it
    assert by_id["d2"].risk == "low"


async def test_get_graph_empty_engagement_returns_an_empty_graph() -> None:
    empty = GraphData(
        documents=[], findings=[], links=[], transaction_severity={}, fallback_pairs=[]
    )
    service, _, _ = _service(pairs=[], data=empty)

    graph = await service.get_graph(engagement_id="eng-1")

    assert graph.nodes == []
    assert graph.edges == []
    assert graph.source == "neo4j"
    assert graph.truncated is False
    assert graph.total_nodes == 0


async def test_get_graph_type_filter_drops_nodes_and_dangling_edges() -> None:
    service, _, _ = _service(
        pairs=[
            _pair("v1", "Acme Corp", "t1", "100.00"),
            _pair("v1", "Acme Corp", "t2", "2321.70"),
        ]
    )

    graph = await service.get_graph(engagement_id="eng-1", types=frozenset({"finding"}))

    assert {n.type for n in graph.nodes} == {"finding"}
    assert graph.edges == []  # cited-by edges need documents, which were filtered out


async def test_get_graph_cap_truncates_deterministically_vendors_and_findings_first() -> None:
    service, _, _ = _service(
        pairs=[
            _pair("v1", "Acme Corp", "t1", "100.00"),
            _pair("v1", "Acme Corp", "t2", "2321.70"),
            _pair("v2", "Globex Inc", "t3", "50.00"),
        ]
    )

    graph = await service.get_graph(engagement_id="eng-1", limit=4)

    assert graph.truncated is True
    assert graph.total_nodes == 9
    assert len(graph.nodes) == 4
    # Vendors (most transactions first), then findings (most severe first).
    assert [n.id for n in graph.nodes] == ["v1", "v2", "f1", "f2"]
    assert graph.edges == []  # no edge survives without transactions/documents


async def test_get_graph_falls_back_to_postgres_when_neo4j_is_down() -> None:
    service, store, _ = _service(fail_list=True)

    graph = await service.get_graph(engagement_id="eng-1")

    assert graph.source == "postgres-fallback"
    assert store.list_calls == 1  # Neo4j was attempted, then the fallback used
    node_ids = {n.id for n in graph.nodes}
    assert node_ids == {"v1", "v2", "t1", "t2", "t3", "d1", "d2", "f1", "f2"}


async def test_get_graph_uses_the_cache_within_ttl_and_invalidation_clears_it() -> None:
    service, _, source = _service(pairs=[_pair("v1", "Acme Corp", "t1", "100.00")])

    await service.get_graph(engagement_id="eng-1")
    await service.get_graph(engagement_id="eng-1")

    assert source.load_calls == 1  # second call served from the 60s cache
    invalidate_graph_cache("eng-1")
    await service.get_graph(engagement_id="eng-1")
    assert source.load_calls == 2


async def test_resolve_vendors_invalidates_the_graph_cache() -> None:
    service, _, source = _service(pairs=[_pair("v1", "Acme Corp", "t1", "100.00")])

    await service.get_graph(engagement_id="eng-1")
    await service.resolve_vendors(engagement_id="eng-1")
    await service.get_graph(engagement_id="eng-1")

    assert source.load_calls == 2


async def test_get_graph_rejects_an_out_of_range_limit() -> None:
    service, _, _ = _service()

    with pytest.raises(ValidationError):
        await service.get_graph(engagement_id="eng-1", limit=0)
    with pytest.raises(ValidationError):
        await service.get_graph(engagement_id="eng-1", limit=201)


async def test_get_graph_rejects_an_unknown_node_type() -> None:
    service, _, _ = _service()

    with pytest.raises(ValidationError):
        await service.get_graph(engagement_id="eng-1", types=frozenset({"anomaly"}))


async def test_get_node_lineage_returns_the_document_chain() -> None:
    service, _, source = _service()
    source.lineage[("document", "d1")] = NodeLineage(
        node_id="d1",
        node_type="document",
        label="invoice-10456.pdf",
        stages=[
            LineageStage("document", "Document", 1, [{"id": "d1", "label": "invoice-10456.pdf"}]),
            LineageStage("chunks", "Chunks", 12),
            LineageStage("embeddings", "Embeddings", 12),
            LineageStage(
                "findings",
                "Findings citing it",
                1,
                [{"id": "f1", "label": "Duplicate payment", "severity": "high"}],
            ),
            LineageStage(
                "reports", "Reports", 1, [{"id": "r1", "label": "Report v1", "status": "draft"}]
            ),
        ],
    )

    lineage = await service.get_node_lineage(
        engagement_id="eng-1", node_type="document", node_id="d1"
    )

    assert [s.key for s in lineage.stages] == [
        "document",
        "chunks",
        "embeddings",
        "findings",
        "reports",
    ]
    assert lineage.stages[3].items[0]["label"] == "Duplicate payment"


async def test_get_node_lineage_raises_not_found_for_an_unknown_node() -> None:
    service, _, _ = _service()

    with pytest.raises(NotFoundError):
        await service.get_node_lineage(
            engagement_id="eng-1", node_type="document", node_id="missing"
        )


async def test_get_node_lineage_rejects_an_unknown_node_type() -> None:
    service, _, _ = _service()

    with pytest.raises(ValidationError):
        await service.get_node_lineage(engagement_id="eng-1", node_type="anomaly", node_id="a1")


def test_parse_graph_params_accepts_valid_input() -> None:
    limit, types = parse_graph_params(200, None)
    assert (limit, types) == (200, None)
    limit, types = parse_graph_params(50, "finding,document")
    assert limit == 50
    assert types == frozenset({"finding", "document"})


def test_parse_graph_params_rejects_bad_input() -> None:
    with pytest.raises(ValidationError):
        parse_graph_params(0, None)
    with pytest.raises(ValidationError):
        parse_graph_params(201, None)
    with pytest.raises(ValidationError):
        parse_graph_params(200, "anomaly")
