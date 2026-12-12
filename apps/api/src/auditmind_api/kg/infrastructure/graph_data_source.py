"""Adapter for the ``GraphDataSource`` port: the Postgres half of the knowledge graph.

Reads other contexts' tables through parameterised raw SQL — the same boundary the
catalog's ``PostgresCatalogSource`` already uses. Every query is engagement-scoped,
and RLS on each source table applies to these reads too, because the session carries
``app.current_user_id``.

Two jobs: (1) ``load_graph_data`` — one coordinated read of documents, findings,
citation edges, per-transaction worst anomaly severity, and the bridge-table
vendor/transaction pairs the graph falls back to when Neo4j is unreachable; (2)
``node_lineage`` — one node's real lineage chain, stage by stage.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.kg.domain.entities import (
    DocumentFindingLink,
    DocumentSummary,
    FindingSummary,
    GraphData,
    LineageStage,
    NodeLineage,
    VendorTransactionEdge,
)

# SQL-side row caps — the graph endpoint caps nodes at 200, so the source never
# ships unbounded rows to the service in the first place. Documents/findings are
# capped at the node cap; citation edges at 5x that (one document cites a finding
# in several chunks, and the edge weight is the chunk count).
_DOCUMENT_LIMIT = 200
_FINDING_LIMIT = 200
_LINK_LIMIT = 1000

_SEVERITY_BY_RANK = {4: "critical", 3: "high", 2: "medium", 1: "low", 0: None}


class PostgresGraphDataSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_graph_data(self, *, engagement_id: str) -> GraphData:
        documents = await self._documents(engagement_id)
        findings = await self._findings(engagement_id)
        links = await self._links(engagement_id)
        transaction_severity = await self._transaction_severity(engagement_id)
        fallback_pairs = await self._fallback_pairs(engagement_id)
        return GraphData(
            documents=documents,
            findings=findings,
            links=links,
            transaction_severity=transaction_severity,
            fallback_pairs=fallback_pairs,
        )

    async def _documents(self, engagement_id: str) -> list[DocumentSummary]:
        result = await self._session.execute(
            text(
                "SELECT id, original_filename, status FROM ingestion.documents "
                "WHERE engagement_id = :eid ORDER BY ingested_at LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": _DOCUMENT_LIMIT},
        )
        return [
            DocumentSummary(id=str(row.id), filename=row.original_filename, status=row.status)
            for row in result.all()
        ]

    async def _findings(self, engagement_id: str) -> list[FindingSummary]:
        result = await self._session.execute(
            text(
                "SELECT id, title, severity, status FROM reporting.findings "
                "WHERE engagement_id = :eid ORDER BY created_at LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": _FINDING_LIMIT},
        )
        return [
            FindingSummary(
                id=str(row.id),
                title=row.title,
                severity=row.severity,
                status=row.status,
            )
            for row in result.all()
        ]

    async def _links(self, engagement_id: str) -> list[DocumentFindingLink]:
        result = await self._session.execute(
            text(
                "SELECT c.document_id AS document_id, fe.finding_id AS finding_id, "
                "       COUNT(*) AS chunk_count "
                "FROM reporting.finding_evidence fe "
                "JOIN ingestion.chunks c ON c.id = fe.chunk_id "
                "WHERE fe.engagement_id = :eid "
                "GROUP BY c.document_id, fe.finding_id LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": _LINK_LIMIT},
        )
        return [
            DocumentFindingLink(
                document_id=str(row.document_id),
                finding_id=str(row.finding_id),
                chunk_count=int(row.chunk_count),
            )
            for row in result.all()
        ]

    async def _transaction_severity(self, engagement_id: str) -> dict[str, str]:
        # Severity is text, so MAX() alphabetically would rank "medium" above "high"
        # — rank numerically in SQL instead, then map back in Python.
        result = await self._session.execute(
            text(
                "SELECT transaction_id, MAX(CASE severity "
                "  WHEN 'critical' THEN 4 WHEN 'high' THEN 3 "
                "  WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END) AS rank "
                "FROM risk.anomalies WHERE engagement_id = :eid "
                "  AND transaction_id IS NOT NULL GROUP BY transaction_id"
            ),
            {"eid": engagement_id},
        )
        severity: dict[str, str] = {}
        for row in result.all():
            label = _SEVERITY_BY_RANK.get(int(row.rank))
            if label is not None:
                severity[str(row.transaction_id)] = label
        return severity

    async def _fallback_pairs(self, engagement_id: str) -> list[VendorTransactionEdge]:
        """Vendor/transaction pairs rebuilt from the Postgres bridge tables — the
        graph's fallback when Neo4j is unreachable. The vendor id is the same stable
        ``neo4j_entity_id`` resolution wrote, so fallback nodes carry the same ids
        as Neo4j nodes and the frontend never sees the source change. The display
        name is the first transaction's raw spelling, the same convention
        ``resolve_vendors`` uses when it picks a vendor's display name."""
        result = await self._session.execute(
            text(
                "SELECT m.neo4j_entity_id AS vendor_id, c.raw_name AS raw_name, "
                "       c.source_transaction_id AS transaction_id, "
                "       t.amount AS amount, t.currency AS currency, "
                "       t.transaction_date AS transaction_date "
                "FROM kg.entity_candidates c "
                "JOIN kg.entity_resolution_map m ON m.candidate_id = c.id "
                "JOIN risk.transactions t ON t.id = c.source_transaction_id "
                "WHERE c.engagement_id = :eid AND c.entity_type = 'vendor' "
                "ORDER BY c.created_at"
            ),
            {"eid": engagement_id},
        )
        pairs: list[VendorTransactionEdge] = []
        seen_vendors: dict[str, str] = {}
        for row in result.all():
            vendor_id = str(row.vendor_id)
            # First spelling wins, per the resolve_vendors convention.
            vendor_name = seen_vendors.setdefault(vendor_id, row.raw_name)
            pairs.append(
                VendorTransactionEdge(
                    vendor_id=vendor_id,
                    vendor_name=vendor_name,
                    transaction_id=str(row.transaction_id),
                    amount=row.amount,
                    currency=row.currency,
                    transaction_date=row.transaction_date,
                )
            )
        return pairs

    async def node_lineage(
        self, *, engagement_id: str, node_type: str, node_id: str
    ) -> NodeLineage | None:
        if node_type == "document":
            return await self._document_lineage(engagement_id, node_id)
        if node_type == "vendor":
            return await self._vendor_lineage(engagement_id, node_id)
        if node_type == "transaction":
            return await self._transaction_lineage(engagement_id, node_id)
        if node_type == "finding":
            return await self._finding_lineage(engagement_id, node_id)
        return None

    async def _document_lineage(self, engagement_id: str, document_id: str) -> NodeLineage | None:
        result = await self._session.execute(
            text(
                "SELECT original_filename FROM ingestion.documents "
                "WHERE engagement_id = :eid AND id = :did"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        row = result.first()
        if row is None:
            return None
        filename = row.original_filename

        result = await self._session.execute(
            text(
                "SELECT COUNT(*) FROM ingestion.chunks "
                "WHERE engagement_id = :eid AND document_id = :did"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        chunk_count = int(result.scalar_one())
        result = await self._session.execute(
            text(
                "SELECT COUNT(*) FROM retrieval.chunk_embeddings ce "
                "JOIN ingestion.chunks c ON c.id = ce.chunk_id "
                "WHERE c.engagement_id = :eid AND c.document_id = :did"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        embedding_count = int(result.scalar_one())
        result = await self._session.execute(
            text(
                "SELECT DISTINCT f.id AS id, f.title AS title, f.severity AS severity "
                "FROM reporting.findings f "
                "JOIN reporting.finding_evidence fe ON fe.finding_id = f.id "
                "JOIN ingestion.chunks c ON c.id = fe.chunk_id "
                "WHERE f.engagement_id = :eid AND c.document_id = :did "
                "ORDER BY f.title"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        findings = [
            {"id": str(r.id), "label": r.title, "severity": r.severity} for r in result.all()
        ]
        finding_ids = [uuid.UUID(f["id"]) for f in findings]
        reports: list[dict[str, str]] = []
        if finding_ids:
            result = await self._session.execute(
                text(
                    "SELECT DISTINCT r.id AS id, r.version AS version, r.status AS status "
                    "FROM reporting.reports r "
                    "JOIN reporting.report_findings rf ON rf.report_id = r.id "
                    "WHERE r.engagement_id = :eid AND rf.finding_id = ANY(:fids) "
                    "ORDER BY r.version"
                ),
                {"eid": engagement_id, "fids": finding_ids},
            )
            reports = [
                {
                    "id": str(r.id),
                    "label": f"Report v{r.version}",
                    "status": r.status,
                }
                for r in result.all()
            ]
        return NodeLineage(
            node_id=document_id,
            node_type="document",
            label=filename,
            stages=[
                LineageStage("document", "Document", 1, [{"id": document_id, "label": filename}]),
                LineageStage("chunks", "Chunks", chunk_count),
                LineageStage("embeddings", "Embeddings", embedding_count),
                LineageStage("findings", "Findings citing it", len(findings), findings),
                LineageStage("reports", "Reports", len(reports), reports),
            ],
        )

    async def _vendor_lineage(self, engagement_id: str, vendor_id: str) -> NodeLineage | None:
        result = await self._session.execute(
            text(
                "SELECT c.raw_name AS raw_name "
                "FROM kg.entity_candidates c "
                "JOIN kg.entity_resolution_map m ON m.candidate_id = c.id "
                "WHERE c.engagement_id = :eid AND c.entity_type = 'vendor' "
                "  AND m.neo4j_entity_id = :vid ORDER BY c.created_at LIMIT 1"
            ),
            {"eid": engagement_id, "vid": vendor_id},
        )
        row = result.first()
        if row is None:
            return None
        vendor_name = row.raw_name
        result = await self._session.execute(
            text(
                "SELECT c.source_transaction_id AS transaction_id, t.amount AS amount, "
                "       t.currency AS currency, t.transaction_date AS transaction_date "
                "FROM kg.entity_candidates c "
                "JOIN kg.entity_resolution_map m ON m.candidate_id = c.id "
                "JOIN risk.transactions t ON t.id = c.source_transaction_id "
                "WHERE c.engagement_id = :eid AND c.entity_type = 'vendor' "
                "  AND m.neo4j_entity_id = :vid ORDER BY t.transaction_date"
            ),
            {"eid": engagement_id, "vid": vendor_id},
        )
        transactions = [
            {
                "id": str(r.transaction_id),
                "label": f"{r.amount} {r.currency}",
                "date": str(r.transaction_date),
            }
            for r in result.all()
        ]
        result = await self._session.execute(
            text(
                "SELECT COUNT(*) FROM risk.anomalies a "
                "JOIN kg.entity_candidates c ON c.source_transaction_id = a.transaction_id "
                "JOIN kg.entity_resolution_map m ON m.candidate_id = c.id "
                "WHERE c.engagement_id = :eid AND c.entity_type = 'vendor' "
                "  AND m.neo4j_entity_id = :vid"
            ),
            {"eid": engagement_id, "vid": vendor_id},
        )
        anomaly_count = int(result.scalar_one())
        return NodeLineage(
            node_id=vendor_id,
            node_type="vendor",
            label=vendor_name,
            stages=[
                LineageStage("vendor", "Vendor", 1, [{"id": vendor_id, "label": vendor_name}]),
                LineageStage("transactions", "Transactions paid", len(transactions), transactions),
                LineageStage("anomalies", "Anomalies on those transactions", anomaly_count),
            ],
        )

    async def _transaction_lineage(
        self, engagement_id: str, transaction_id: str
    ) -> NodeLineage | None:
        result = await self._session.execute(
            text(
                "SELECT amount, currency, transaction_date, "
                "       raw_payload ->> 'vendor_name' AS vendor_name "
                "FROM risk.transactions "
                "WHERE engagement_id = :eid AND id = :tid"
            ),
            {"eid": engagement_id, "tid": transaction_id},
        )
        row = result.first()
        if row is None:
            return None
        label = f"{row.amount} {row.currency}"
        vendor_name = row.vendor_name
        vendor_id: str | None = None
        if vendor_name:
            result = await self._session.execute(
                text(
                    "SELECT m.neo4j_entity_id AS vendor_id "
                    "FROM kg.entity_candidates c "
                    "JOIN kg.entity_resolution_map m ON m.candidate_id = c.id "
                    "WHERE c.engagement_id = :eid AND c.entity_type = 'vendor' "
                    "  AND c.source_transaction_id = :tid LIMIT 1"
                ),
                {"eid": engagement_id, "tid": transaction_id},
            )
            vendor_row = result.first()
            vendor_id = str(vendor_row.vendor_id) if vendor_row is not None else None
        result = await self._session.execute(
            text(
                "SELECT id, anomaly_type, severity FROM risk.anomalies "
                "WHERE engagement_id = :eid AND transaction_id = :tid ORDER BY severity"
            ),
            {"eid": engagement_id, "tid": transaction_id},
        )
        anomalies = [
            {"id": str(r.id), "label": r.anomaly_type, "severity": r.severity} for r in result.all()
        ]
        result = await self._session.execute(
            text(
                "SELECT score FROM risk.risk_scores "
                "WHERE engagement_id = :eid AND subject_type = 'transaction' "
                "  AND subject_id = :tid ORDER BY computed_at DESC LIMIT 1"
            ),
            {"eid": engagement_id, "tid": transaction_id},
        )
        score_row = result.first()
        score = str(score_row.score) if score_row is not None else None
        stages = [
            LineageStage(
                "transaction",
                "Transaction",
                1,
                [{"id": transaction_id, "label": label}],
            ),
        ]
        if vendor_id is not None:
            stages.append(
                LineageStage(
                    "vendor",
                    "Paid to",
                    1,
                    [{"id": vendor_id, "label": vendor_name or vendor_id}],
                )
            )
        stages.append(LineageStage("anomalies", "Anomalies flagged", len(anomalies), anomalies))
        if score is not None:
            stages.append(
                LineageStage(
                    "risk_score", "Latest risk score", 1, [{"id": transaction_id, "label": score}]
                )
            )
        return NodeLineage(
            node_id=transaction_id, node_type="transaction", label=label, stages=stages
        )

    async def _finding_lineage(self, engagement_id: str, finding_id: str) -> NodeLineage | None:
        result = await self._session.execute(
            text(
                "SELECT title, severity, status FROM reporting.findings "
                "WHERE engagement_id = :eid AND id = :fid"
            ),
            {"eid": engagement_id, "fid": finding_id},
        )
        row = result.first()
        if row is None:
            return None
        title = row.title
        result = await self._session.execute(
            text(
                "SELECT DISTINCT d.id AS id, d.original_filename AS filename "
                "FROM ingestion.documents d "
                "JOIN ingestion.chunks c ON c.document_id = d.id "
                "JOIN reporting.finding_evidence fe ON fe.chunk_id = c.id "
                "WHERE fe.engagement_id = :eid AND fe.finding_id = :fid "
                "ORDER BY d.original_filename"
            ),
            {"eid": engagement_id, "fid": finding_id},
        )
        documents = [{"id": str(r.id), "label": r.filename} for r in result.all()]
        result = await self._session.execute(
            text(
                "SELECT r.id AS id, r.version AS version, r.status AS status "
                "FROM reporting.reports r "
                "JOIN reporting.report_findings rf ON rf.report_id = r.id "
                "WHERE r.engagement_id = :eid AND rf.finding_id = :fid "
                "ORDER BY r.version"
            ),
            {"eid": engagement_id, "fid": finding_id},
        )
        reports = [
            {"id": str(r.id), "label": f"Report v{r.version}", "status": r.status}
            for r in result.all()
        ]
        return NodeLineage(
            node_id=finding_id,
            node_type="finding",
            label=title,
            stages=[
                LineageStage(
                    "finding",
                    "Finding",
                    1,
                    [
                        {
                            "id": finding_id,
                            "label": title,
                            "severity": row.severity,
                            "status": row.status,
                        }
                    ],
                ),
                LineageStage("documents", "Evidence documents", len(documents), documents),
                LineageStage("reports", "Reports including it", len(reports), reports),
            ],
        )
