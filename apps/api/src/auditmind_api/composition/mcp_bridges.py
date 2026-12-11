"""Composition root — wiring that spans bounded contexts (MCP side).

This package sits *outside* every bounded context (and outside the
import-linter containers, exactly like ``auditmind_api.main``): it is
the one place allowed to know about two contexts at once, so it can
adapt one context's public service to another context's port. No
bounded context imports this package's internals back, and nothing in
here contains business logic of its own — only adapters and factories.

Why the MCP readers live here and nowhere else: ``mcp`` needs read
access to the ledger (``risk``), documents (``ingestion``), and the
knowledge graph (``kg``), plus the reporting service's draft-finding
creation — but the import-linter contract puts all contexts in one
layer, so no context may import another. Each reader is the
implementation of an ``mcp`` port, built where cross-context knowledge
is allowed to live, over parameterised raw SQL (the same boundary the
catalog's ``PostgresCatalogSource`` and the kg's
``PostgresGraphDataSource`` already use). Every query is
engagement-scoped, and RLS on each source table applies to these reads
too, because the session carries ``app.current_user_id``.

The graph reader is Postgres-backed in v1 (the same fallback data the
kg context itself uses when Neo4j is unreachable) — no Neo4j
dependency, and the frontend never sees the source change.
"""

from __future__ import annotations

from collections import defaultdict, deque
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.kg.infrastructure.graph_data_source import PostgresGraphDataSource
from auditmind_api.mcp.application.services import McpService
from auditmind_api.mcp.infrastructure.external_client import (
    StreamableHttpExternalMcpTransport,
)
from auditmind_api.mcp.infrastructure.repository import (
    PostgresExternalMcpServerRepository,
    PostgresMcpCallLogRepository,
)
from auditmind_api.reporting.domain.entities import FindingSeverity
from auditmind_api.reporting.interface.dependencies import get_reporting_service
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.settings import Settings

# SQL-side row caps — the service clamps limits too; the readers never
# ship unbounded rows in the first place.
_ROW_LIMIT = 100


def _tx_row(row: Any) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "amount": str(row.amount),
        "currency": row.currency,
        "transaction_date": row.transaction_date.isoformat(),
        "source_system": row.source_system,
        "raw_payload": dict(row.raw_payload),
    }


class PostgresLedgerReader:
    """``LedgerReader`` over ``risk.transactions`` / ``risk.anomalies``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_transactions(self, *, engagement_id: str, limit: int) -> list[dict[str, Any]]:
        result = await self._session.execute(
            text(
                "SELECT id, amount, currency, transaction_date, "
                "source_system, raw_payload FROM risk.transactions "
                "WHERE engagement_id = :eid "
                "ORDER BY transaction_date DESC, created_at DESC "
                "LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": min(limit, _ROW_LIMIT)},
        )
        return [_tx_row(row) for row in result.all()]

    async def get_transaction(
        self, *, engagement_id: str, transaction_id: str
    ) -> dict[str, Any] | None:
        result = await self._session.execute(
            text(
                "SELECT id, amount, currency, transaction_date, "
                "source_system, raw_payload FROM risk.transactions "
                "WHERE engagement_id = :eid AND id = :tid"
            ),
            {"eid": engagement_id, "tid": transaction_id},
        )
        row = result.first()
        return _tx_row(row) if row is not None else None

    async def list_anomalies(
        self, *, engagement_id: str, limit: int, severity: str | None = None
    ) -> list[dict[str, Any]]:
        if severity is None:
            result = await self._session.execute(
                text(
                    "SELECT id, transaction_id, anomaly_type, severity, "
                    "status, details, detected_at FROM risk.anomalies "
                    "WHERE engagement_id = :eid "
                    "ORDER BY detected_at DESC LIMIT :limit"
                ),
                {"eid": engagement_id, "limit": min(limit, _ROW_LIMIT)},
            )
        else:
            result = await self._session.execute(
                text(
                    "SELECT id, transaction_id, anomaly_type, severity, "
                    "status, details, detected_at FROM risk.anomalies "
                    "WHERE engagement_id = :eid AND severity = :sev "
                    "ORDER BY detected_at DESC LIMIT :limit"
                ),
                {
                    "eid": engagement_id,
                    "sev": severity,
                    "limit": min(limit, _ROW_LIMIT),
                },
            )
        return [
            {
                "id": str(row.id),
                "transaction_id": (str(row.transaction_id) if row.transaction_id else None),
                "anomaly_type": row.anomaly_type,
                "severity": row.severity,
                "status": row.status,
                "details": dict(row.details),
                "detected_at": row.detected_at.isoformat(),
            }
            for row in result.all()
        ]


class PostgresDocumentReader:
    """``DocumentReader`` over ``ingestion.documents`` / ``ingestion.chunks``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search_documents(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[dict[str, Any]]:
        # Full-text search over the chunks' generated search_vector (the
        # same keyword leg retrieval uses), one row per matching document
        # with the best matching chunk as the excerpt.
        result = await self._session.execute(
            text(
                "SELECT d.id AS document_id, d.original_filename AS filename, "
                "d.status AS status, c.id AS chunk_id, "
                "left(c.text, 300) AS excerpt "
                "FROM ingestion.chunks c "
                "JOIN ingestion.documents d ON d.id = c.document_id "
                "WHERE c.engagement_id = :eid "
                "  AND c.search_vector @@ plainto_tsquery('english', :q) "
                "ORDER BY ts_rank(c.search_vector, plainto_tsquery('english', :q)) DESC "
                "LIMIT :limit"
            ),
            {"eid": engagement_id, "q": query, "limit": min(limit, _ROW_LIMIT)},
        )
        seen: set[str] = set()
        documents: list[dict[str, Any]] = []
        for row in result.all():
            doc_id = str(row.document_id)
            if doc_id in seen:
                continue
            seen.add(doc_id)
            documents.append(
                {
                    "id": doc_id,
                    "filename": row.filename,
                    "status": row.status,
                    "matching_chunk_id": str(row.chunk_id),
                    "excerpt": row.excerpt,
                }
            )
        return documents

    async def get_document(self, *, engagement_id: str, document_id: str) -> dict[str, Any] | None:
        result = await self._session.execute(
            text(
                "SELECT id, original_filename, status, mime_type, "
                "sha256_hash, ingested_at FROM ingestion.documents "
                "WHERE engagement_id = :eid AND id = :did"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        row = result.first()
        if row is None:
            return None
        return {
            "id": str(row.id),
            "filename": row.original_filename,
            "status": row.status,
            "mime_type": row.mime_type,
            "sha256_hash": row.sha256_hash,
            "ingested_at": row.ingested_at.isoformat(),
        }

    async def get_chunk(self, *, engagement_id: str, chunk_id: str) -> dict[str, Any] | None:
        result = await self._session.execute(
            text(
                "SELECT id, document_id, chunk_index, text, char_start, "
                "char_end FROM ingestion.chunks "
                "WHERE engagement_id = :eid AND id = :cid"
            ),
            {"eid": engagement_id, "cid": chunk_id},
        )
        row = result.first()
        if row is None:
            return None
        return {
            "id": str(row.id),
            "document_id": str(row.document_id),
            "chunk_index": row.chunk_index,
            "text": row.text,
            "char_start": row.char_start,
            "char_end": row.char_end,
        }

    async def list_chunks(
        self, *, engagement_id: str, document_id: str, limit: int
    ) -> list[dict[str, Any]]:
        result = await self._session.execute(
            text(
                "SELECT id, chunk_index, text, char_start, char_end "
                "FROM ingestion.chunks "
                "WHERE engagement_id = :eid AND document_id = :did "
                "ORDER BY chunk_index LIMIT :limit"
            ),
            {
                "eid": engagement_id,
                "did": document_id,
                "limit": min(limit, _ROW_LIMIT),
            },
        )
        return [
            {
                "id": str(row.id),
                "chunk_index": row.chunk_index,
                "text": row.text,
                "char_start": row.char_start,
                "char_end": row.char_end,
            }
            for row in result.all()
        ]


class PostgresGraphReader:
    """``GraphReader`` over the kg context's Postgres fallback data."""

    def __init__(self, session: AsyncSession) -> None:
        self._source = PostgresGraphDataSource(session)

    async def graph_traverse(
        self, *, engagement_id: str, node_id: str, depth: int
    ) -> dict[str, Any]:
        data = await self._source.load_graph_data(engagement_id=engagement_id)
        # Adjacency over the two real edge kinds: document<->finding
        # (citation) and vendor<->transaction (paid). Node ids are
        # prefixed by kind, e.g. "document:<uuid>", "vendor:<name>".
        adjacency: dict[str, set[str]] = defaultdict(set)
        node_kinds: dict[str, str] = {}
        for link in data.links:
            doc = f"document:{link.document_id}"
            finding = f"finding:{link.finding_id}"
            adjacency[doc].add(finding)
            adjacency[finding].add(doc)
            node_kinds[doc] = "document"
            node_kinds[finding] = "finding"
        for pair in data.fallback_pairs:
            vendor = f"vendor:{pair.vendor_name}"
            transaction = f"transaction:{pair.transaction_id}"
            adjacency[vendor].add(transaction)
            adjacency[transaction].add(vendor)
            node_kinds[vendor] = "vendor"
            node_kinds[transaction] = "transaction"
        if node_id not in adjacency and node_id not in node_kinds:
            return {"node_id": node_id, "nodes": [], "edges": []}
        visited: dict[str, int] = {node_id: 0}
        queue: deque[str] = deque([node_id])
        edges: list[dict[str, str]] = []
        while queue:
            current = queue.popleft()
            current_depth = visited[current]
            if current_depth >= depth:
                continue
            for neighbour in sorted(adjacency.get(current, ())):
                edges.append({"from": current, "to": neighbour})
                if neighbour not in visited:
                    visited[neighbour] = current_depth + 1
                    queue.append(neighbour)
        nodes = [
            {"id": node, "kind": node_kinds.get(node, "unknown"), "depth": d}
            for node, d in sorted(visited.items(), key=lambda item: item[1])
        ]
        return {"node_id": node_id, "nodes": nodes, "edges": edges}

    async def list_vendors(self, *, engagement_id: str) -> list[dict[str, Any]]:
        data = await self._source.load_graph_data(engagement_id=engagement_id)
        counts: dict[str, dict[str, Any]] = {}
        for pair in data.fallback_pairs:
            entry = counts.setdefault(
                pair.vendor_id,
                {
                    "vendor_id": pair.vendor_id,
                    "vendor": pair.vendor_name,
                    "transaction_count": 0,
                    "total_amount": Decimal("0"),
                    "currency": pair.currency,
                },
            )
            entry["transaction_count"] += 1
            entry["total_amount"] += pair.amount
        return [
            {
                "vendor_id": entry["vendor_id"],
                "vendor": entry["vendor"],
                "transaction_count": entry["transaction_count"],
                "total_amount": str(entry["total_amount"]),
                "currency": entry["currency"],
            }
            for entry in sorted(counts.values(), key=lambda e: e["transaction_count"], reverse=True)
        ]


class ReportingFindingDraftSink:
    """``FindingDraftSink`` via ``ReportingService.create_finding``.

    ``create_finding`` always creates a ``draft`` finding — nothing is
    audit-ready until a human confirms it — so the MCP layer cannot
    post a finding by accident or by design.
    """

    def __init__(self, *, session: AsyncSession, settings: Settings) -> None:
        self._reporting = get_reporting_service(session=session, settings=settings)

    async def propose_finding_draft(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
        control_id: str | None = None,
    ) -> str:
        finding = await self._reporting.create_finding(
            engagement_id=engagement_id,
            title=title,
            description=description,
            severity=FindingSeverity(severity),
            created_by=created_by,
            control_id=control_id,
            ai_model_alias="mcp",
        )
        return finding.id


def build_mcp_service(*, session: AsyncSession, settings: Settings) -> McpService:
    """Builds the MCP service with its cross-context bridges wired."""
    return McpService(
        ledger_reader=PostgresLedgerReader(session),
        document_reader=PostgresDocumentReader(session),
        graph_reader=PostgresGraphReader(session),
        finding_draft_sink=ReportingFindingDraftSink(session=session, settings=settings),
        external_server_repository=PostgresExternalMcpServerRepository(session),
        call_log_repository=PostgresMcpCallLogRepository(session),
        external_transport=StreamableHttpExternalMcpTransport(),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )


__all__ = [
    "PostgresDocumentReader",
    "PostgresGraphReader",
    "PostgresLedgerReader",
    "ReportingFindingDraftSink",
    "build_mcp_service",
]
