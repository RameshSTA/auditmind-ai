"""HTTP routes for the knowledge_graph bounded context — vendor resolution and vendor-360 reads."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.kg.application.services import KnowledgeGraphService
from auditmind_api.kg.domain.entities import (
    GRAPH_MAX_NODES,
    GRAPH_NODE_TYPES,
    EmployeeTestRecord,
    GraphTestResult,
    KnowledgeGraph,
    NodeLineage,
    VendorEntity,
    VendorNetwork,
)
from auditmind_api.kg.interface.dependencies import get_knowledge_graph_service
from auditmind_api.kg.interface.schemas import RunGraphTestsRequest
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["knowledge_graph"])


def parse_graph_params(limit: int, types: str | None) -> tuple[int, frozenset[str] | None]:
    """Validates the graph endpoint's query params — a pure function so the unit
    tests can prove the bounds without standing up the app. ``limit`` is 1..200
    (the hard node cap); ``types`` is a comma-separated subset of the four node
    types, or None for all of them."""
    if not 1 <= limit <= GRAPH_MAX_NODES:
        raise ValidationError(f"limit must be between 1 and {GRAPH_MAX_NODES}.")
    if types is None or types.strip() == "":
        return limit, None
    wanted = frozenset(t.strip() for t in types.split(",") if t.strip() != "")
    unknown = wanted - frozenset(GRAPH_NODE_TYPES)
    if unknown:
        raise ValidationError(f"Unknown node type(s): {', '.join(sorted(unknown))}.")
    return limit, wanted


def _vendor_response(vendor: VendorEntity) -> dict[str, object]:
    return {
        "id": vendor.id,
        "name": vendor.name,
        "normalized_name": vendor.normalized_name,
        "transaction_count": vendor.transaction_count,
        "total_amount_by_currency": {
            currency: str(amount) for currency, amount in vendor.total_amount_by_currency.items()
        },
        # Master-data attributes from the Neo4j Vendor node's own properties.
        # The bank account is its last four digits only — never the full number.
        "bank_account_last4": vendor.bank_account_last4,
        "created_by": vendor.created_by,
        "approved_by": vendor.approved_by,
        "created_date": (
            vendor.created_date.isoformat() if vendor.created_date is not None else None
        ),
    }


def _vendor_network_response(network: VendorNetwork) -> dict[str, object]:
    return {
        **_vendor_response(network.vendor),
        "transactions": [
            {
                "transaction_id": t.transaction_id,
                "amount": str(t.amount),
                "currency": t.currency,
                "transaction_date": t.transaction_date.isoformat(),
            }
            for t in network.transactions
        ],
    }


def _graph_response(graph: KnowledgeGraph) -> dict[str, object]:
    return {
        "nodes": [
            {
                "id": n.id,
                "type": n.type,
                "label": n.label,
                "risk": n.risk,
                "detail": n.detail,
            }
            for n in graph.nodes
        ],
        "edges": [
            {"source": e.source, "target": e.target, "label": e.label, "weight": e.weight}
            for e in graph.edges
        ],
        "source": graph.source,
        "truncated": graph.truncated,
        "total_nodes": graph.total_nodes,
        "counts": {
            node_type: sum(1 for n in graph.nodes if n.type == node_type)
            for node_type in GRAPH_NODE_TYPES
        },
    }


def _lineage_response(lineage: NodeLineage) -> dict[str, object]:
    return {
        "node": {
            "id": lineage.node_id,
            "type": lineage.node_type,
            "label": lineage.label,
        },
        "stages": [
            {
                "key": s.key,
                "label": s.label,
                "count": s.count,
                "items": s.items,
            }
            for s in lineage.stages
        ],
    }


@router.get("/v1/engagements/{engagement_id}/knowledge-graph/graph")
async def get_graph(
    limit: int = Query(default=GRAPH_MAX_NODES, ge=1, le=GRAPH_MAX_NODES),
    types: str | None = Query(default=None),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> dict[str, object]:
    """The engagement knowledge graph as nodes + edges — vendors and transactions
    from Neo4j, documents and findings (plus the citation edges between them) from
    Postgres, risk from real severities. Capped at ``limit`` nodes (hard ceiling
    200); ``types`` narrows to a comma-separated subset of
    document/vendor/transaction/finding. ``source`` says honestly where the
    vendor/transaction half came from ("neo4j", or "postgres-fallback" when Neo4j
    was unreachable). Read-only, so — like every other read in this codebase — it
    is not written to the audit trail; only writes are audit-logged. RLS applies
    to the Postgres half; the Neo4j half filters on ``engagement_id`` in Cypher."""
    parsed_limit, wanted = parse_graph_params(limit, types)
    graph = await kg_service.get_graph(
        engagement_id=membership.engagement_id, limit=parsed_limit, types=wanted
    )
    return _graph_response(graph)


@router.get("/v1/engagements/{engagement_id}/knowledge-graph/nodes/{node_type}/{node_id}/lineage")
async def get_node_lineage(
    node_type: str,
    node_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> dict[str, object]:
    """One node's lineage chain — document → chunk → embedding → finding → report,
    or the equivalent real chain for a vendor, transaction, or finding. Unknown
    type is a 400; a node that doesn't exist in this engagement is a 404."""
    lineage = await kg_service.get_node_lineage(
        engagement_id=membership.engagement_id, node_type=node_type, node_id=node_id
    )
    return _lineage_response(lineage)


@router.post("/v1/engagements/{engagement_id}/knowledge-graph/resolve")
async def resolve_vendors(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> dict[str, object]:
    """Resolves vendor entities from the engagement's current transactions into the graph —
    reads ``risk.transactions``, groups by normalized vendor name, and upserts Vendor/Transaction
    nodes and PAID edges into Neo4j. Idempotent and self-healing: safe to call again after
    importing more transactions (see ``KnowledgeGraphService.resolve_vendors``'s docstring for
    exactly what "self-healing" means here)."""
    newly_resolved_count = await kg_service.resolve_vendors(engagement_id=membership.engagement_id)
    return {"newly_resolved_count": newly_resolved_count}


@router.get("/v1/engagements/{engagement_id}/knowledge-graph/vendors")
async def list_vendors(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> list[dict[str, object]]:
    """Lists every resolved vendor for this engagement with aggregate transaction stats — the
    graph is this context's read model (Neo4j), not the Postgres bridge tables."""
    vendors = await kg_service.list_vendors(engagement_id=membership.engagement_id)
    return [_vendor_response(v) for v in vendors]


@router.get("/v1/engagements/{engagement_id}/knowledge-graph/vendors/{vendor_id}")
async def get_vendor(
    vendor_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> dict[str, object]:
    """The "vendor 360" view (the fraud-investigation persona) — a vendor plus every
    transaction paid to it. A ``vendor_id`` belonging to another engagement is indistinguishable
    from one that doesn't exist at all (404 either way) — Neo4j has no Row-Level Security of
    its own, so this endpoint's isolation depends on the graph query itself always filtering by
    ``engagement_id`` (proven in ``test_knowledge_graph_isolation.py``, not assumed)."""
    network = await kg_service.get_vendor_network(
        engagement_id=membership.engagement_id, vendor_id=vendor_id
    )
    return _vendor_network_response(network)


def _graph_test_response(result: GraphTestResult) -> dict[str, object]:
    return {
        "test_id": result.test_id,
        "name": result.name,
        "description": result.description,
        "verdict": result.verdict,
        "graph_source": result.graph_source,
        "evaluated_vendor_count": result.evaluated_vendor_count,
        "notes": result.notes,
        "exceptions": [
            {
                "test_id": exception.test_id,
                "vendor_id": exception.vendor_id,
                "vendor_name": exception.vendor_name,
                "path": exception.path,
                "severity": exception.severity,
                "evidence": exception.evidence,
                "finding_id": exception.finding_id,
            }
            for exception in result.exceptions
        ],
    }


@router.get("/v1/engagements/{engagement_id}/knowledge-graph/tests")
async def list_graph_tests(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> list[dict[str, str]]:
    """The three pre-built graph tests — id, name, and what each one checks and
    needs. Static metadata; run them with POST .../tests/run."""
    return kg_service.list_graph_tests()


@router.post("/v1/engagements/{engagement_id}/knowledge-graph/tests/run")
async def run_graph_tests_endpoint(
    body: RunGraphTestsRequest = RunGraphTestsRequest(),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    db_user: User = Depends(get_current_db_user),
    kg_service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> list[dict[str, object]]:
    """Runs the three pre-built graph tests against the engagement's graph —
    vendor identities from Neo4j (or the Postgres fallback, honestly labelled
    per test in ``graph_source``), vendor attributes from the transaction
    records the graph was built from. Each test returns ``exception``,
    ``no_exception`` or ``no_data`` (inputs absent — never a pass on empty
    input). With ``create_findings``, every exception becomes a draft finding
    with the graph path inside its description, and the exception carries its
    ``finding_id``. ``employees`` optionally supplies the roster test (a)
    matches against; omitted, the demo roster is used."""
    employees = (
        [EmployeeTestRecord(name=e.name, bank_account=e.bank_account) for e in body.employees]
        if body.employees is not None
        else None
    )
    results = await kg_service.run_graph_tests(
        engagement_id=membership.engagement_id,
        employees=employees,
        create_findings=body.create_findings,
        created_by=db_user.id,
    )
    return [_graph_test_response(result) for result in results]
