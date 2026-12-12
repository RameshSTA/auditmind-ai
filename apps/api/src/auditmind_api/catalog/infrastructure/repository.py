"""Catalog infrastructure — raw-SQL reads over other contexts' tables.

The catalog is a *view*, not an owner: its source queries the real tables
(``ingestion.documents``, ``risk.transactions``, ``reporting.findings``) through
parameterised raw SQL, the same boundary the shared audit recorder already uses.
Row counts, samples and lineage are therefore always the live truth — the catalog
cannot drift from the data it describes. RLS on each source table applies to these
reads too, because the session carries ``app.current_user_id``.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from auditmind_api.catalog.domain.entities import (
    DatasetColumn,
    DatasetMetadata,
    LineageEdge,
    LineageGraph,
    LineageNode,
)
from auditmind_api.catalog.infrastructure.models import DatasetMetadataModel


class _DatasetDefinition(TypedDict):
    table: str
    order_by: str
    breakdown_column: str
    columns: list[DatasetColumn]
    sample_columns: str


# Schema definitions for each dataset — column name, SQL type label, plain-language
# meaning. The *data* (counts, samples) is always read live; only the schema
# description is static, because it describes the table's fixed shape.
_DATASETS: dict[str, _DatasetDefinition] = {
    "documents": {
        "table": "ingestion.documents",
        "order_by": "ingested_at DESC",
        "breakdown_column": "status",
        "columns": [
            DatasetColumn("id", "uuid", "Document id"),
            DatasetColumn("original_filename", "text", "Original file name"),
            DatasetColumn("mime_type", "text", "File type (MIME)"),
            DatasetColumn("status", "text", "received / parsed / failed"),
            DatasetColumn("sha256_hash", "text", "Content hash — dedup key"),
            DatasetColumn("ingested_at", "timestamptz", "Upload time"),
            DatasetColumn("ingested_by", "uuid", "Uploader (user id)"),
        ],
        "sample_columns": "id, original_filename, mime_type, status, ingested_at",
    },
    "transactions": {
        "table": "risk.transactions",
        "order_by": "created_at DESC",
        "breakdown_column": "source_system",
        "columns": [
            DatasetColumn("id", "uuid", "Transaction id"),
            DatasetColumn("source_system", "text", "Source system the row came from"),
            DatasetColumn("amount", "numeric(18,2)", "Amount"),
            DatasetColumn("currency", "text", "ISO currency code"),
            DatasetColumn("transaction_date", "date", "Transaction date"),
            DatasetColumn("created_at", "timestamptz", "Import time"),
            DatasetColumn("created_by", "uuid", "Importer (user id)"),
        ],
        "sample_columns": "id, source_system, amount, currency, transaction_date",
    },
    "findings": {
        "table": "reporting.findings",
        "order_by": "created_at DESC",
        "breakdown_column": "status",
        "columns": [
            DatasetColumn("id", "uuid", "Finding id"),
            DatasetColumn("control_id", "text", "Control reference, if any"),
            DatasetColumn("title", "text", "Finding title"),
            DatasetColumn("severity", "text", "low / medium / high / critical"),
            DatasetColumn("status", "text", "draft / confirmed / rejected"),
            DatasetColumn("created_at", "timestamptz", "Creation time"),
            DatasetColumn("created_by", "uuid", "Author (user id)"),
        ],
        "sample_columns": "id, title, severity, status, created_at",
    },
}


def _jsonable(value: object) -> object:
    """Makes a row value safe for JSON: datetimes/dates to ISO, Decimal to float,
    UUIDs to strings — the same concern any API serializer has, done at the read
    boundary so the service stays pure."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class PostgresCatalogSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def dataset_row_count(self, *, engagement_id: str, dataset_key: str) -> int:
        definition = _DATASETS[dataset_key]
        result = await self._session.execute(
            text(f"SELECT COUNT(*) FROM {definition['table']} WHERE engagement_id = :eid"),  # noqa: S608
            {"eid": engagement_id},
        )
        return int(result.scalar_one())

    async def get_columns(
        self, *, engagement_id: str, dataset_key: str
    ) -> list[DatasetColumn] | None:
        definition = _DATASETS.get(dataset_key)
        if definition is None:
            return None
        return list(definition["columns"])

    async def sample_rows(
        self, *, engagement_id: str, dataset_key: str, limit: int
    ) -> list[dict[str, object]]:
        definition = _DATASETS[dataset_key]
        result = await self._session.execute(
            text(
                f"SELECT {definition['sample_columns']} FROM {definition['table']} "  # noqa: S608
                f"WHERE engagement_id = :eid ORDER BY {definition['order_by']} "
                "LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": limit},
        )
        columns = list(result.keys())
        return [
            {name: _jsonable(value) for name, value in zip(columns, row, strict=True)}
            for row in result.all()
        ]

    async def status_breakdown(self, *, engagement_id: str, dataset_key: str) -> dict[str, int]:
        definition = _DATASETS[dataset_key]
        result = await self._session.execute(
            text(
                f"SELECT {definition['breakdown_column']} AS bucket, COUNT(*) AS n "  # noqa: S608
                f"FROM {definition['table']} WHERE engagement_id = :eid "
                f"GROUP BY {definition['breakdown_column']} ORDER BY n DESC"
            ),
            {"eid": engagement_id},
        )
        return {str(row.bucket): int(row.n) for row in result.all()}

    async def lineage(
        self, *, engagement_id: str, node_type: str | None, node_id: str | None
    ) -> LineageGraph:
        """Engagement graph from the real edges. A ``document`` filter narrows to that
        document's chunks and the findings citing them; a ``transaction`` filter narrows
        to that transaction's anomalies."""
        counts = await self._counts(engagement_id)
        if node_type == "document" and node_id is not None:
            return await self._document_lineage(engagement_id, node_id)
        if node_type == "transaction" and node_id is not None:
            return await self._transaction_lineage(engagement_id, node_id)
        nodes = [
            LineageNode("documents", "dataset", "Evidence documents", counts["documents"]),
            LineageNode("chunks", "dataset", "Chunks", counts["chunks"]),
            LineageNode("embeddings", "dataset", "Chunk embeddings", counts["embeddings"]),
            LineageNode("transactions", "dataset", "Transactions", counts["transactions"]),
            LineageNode("anomalies", "dataset", "Anomalies", counts["anomalies"]),
            LineageNode("findings", "dataset", "Findings", counts["findings"]),
        ]
        edges = [
            LineageEdge("documents", "chunks", "chunked into", counts["chunks"]),
            LineageEdge("chunks", "embeddings", "embedded as", counts["embeddings"]),
            LineageEdge("chunks", "findings", "cited by", counts["evidence"]),
            LineageEdge("transactions", "anomalies", "flagged as", counts["anomalies"]),
        ]
        # ETL-produced lineage: one node per pipeline target table, one edge
        # per (source, target) pair, counts summed over runs. The query reads
        # the etl schema's own table with raw SQL — the same cross-context
        # read pattern the rest of this source uses — never etl internals.
        etl_rows = await self._session.execute(
            text(
                "SELECT source_dataset_key, target_dataset_key, label, "
                "SUM(count) AS total FROM etl.lineage_edges "
                "WHERE engagement_id = :eid "
                "GROUP BY source_dataset_key, target_dataset_key, label "
                "ORDER BY target_dataset_key"
            ),
            {"eid": engagement_id},
        )
        target_counts: dict[str, int] = {}
        etl_edges: list[LineageEdge] = []
        for row in etl_rows.all():
            target = str(row.target_dataset_key)
            total = int(row.total)
            target_counts[target] = target_counts.get(target, 0) + total
            etl_edges.append(
                LineageEdge(
                    str(row.source_dataset_key),
                    target,
                    str(row.label),
                    total,
                )
            )
        for target, total in target_counts.items():
            nodes.append(LineageNode(target, "dataset", target.replace("_", " ").title(), total))
        edges.extend(etl_edges)
        return LineageGraph(nodes=nodes, edges=edges)

    async def _counts(self, engagement_id: str) -> dict[str, int]:
        queries = {
            "documents": "SELECT COUNT(*) FROM ingestion.documents WHERE engagement_id = :eid",
            "chunks": "SELECT COUNT(*) FROM ingestion.chunks WHERE engagement_id = :eid",
            "embeddings": (
                "SELECT COUNT(*) FROM retrieval.chunk_embeddings ce "
                "JOIN ingestion.chunks c ON c.id = ce.chunk_id "
                "WHERE c.engagement_id = :eid"
            ),
            "transactions": "SELECT COUNT(*) FROM risk.transactions WHERE engagement_id = :eid",
            "anomalies": "SELECT COUNT(*) FROM risk.anomalies WHERE engagement_id = :eid",
            "findings": "SELECT COUNT(*) FROM reporting.findings WHERE engagement_id = :eid",
            "evidence": (
                "SELECT COUNT(*) FROM reporting.finding_evidence fe "
                "JOIN reporting.findings f ON f.id = fe.finding_id "
                "WHERE f.engagement_id = :eid"
            ),
        }
        counts: dict[str, int] = {}
        for key, sql in queries.items():
            result = await self._session.execute(text(sql), {"eid": engagement_id})
            counts[key] = int(result.scalar_one())
        return counts

    async def _document_lineage(self, engagement_id: str, document_id: str) -> LineageGraph:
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
                "SELECT COUNT(DISTINCT fe.finding_id) FROM reporting.finding_evidence fe "
                "JOIN ingestion.chunks c ON c.id = fe.chunk_id "
                "WHERE c.engagement_id = :eid AND c.document_id = :did"
            ),
            {"eid": engagement_id, "did": document_id},
        )
        finding_count = int(result.scalar_one())
        return LineageGraph(
            nodes=[
                LineageNode(document_id, "document", "Document", 1),
                LineageNode("chunks", "dataset", "Chunks", chunk_count),
                LineageNode("findings", "dataset", "Findings citing it", finding_count),
            ],
            edges=[
                LineageEdge(document_id, "chunks", "chunked into", chunk_count),
                LineageEdge("chunks", "findings", "cited by", finding_count),
            ],
        )

    async def _transaction_lineage(self, engagement_id: str, transaction_id: str) -> LineageGraph:
        result = await self._session.execute(
            text(
                "SELECT COUNT(*) FROM risk.anomalies "
                "WHERE engagement_id = :eid AND transaction_id = :tid"
            ),
            {"eid": engagement_id, "tid": transaction_id},
        )
        anomaly_count = int(result.scalar_one())
        return LineageGraph(
            nodes=[
                LineageNode(transaction_id, "transaction", "Transaction", 1),
                LineageNode("anomalies", "dataset", "Anomalies", anomaly_count),
            ],
            edges=[
                LineageEdge(transaction_id, "anomalies", "flagged as", anomaly_count),
            ],
        )


class PostgresDatasetMetadataRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, engagement_id: str, dataset_key: str) -> DatasetMetadata | None:
        result = await self._session.execute(
            select(DatasetMetadataModel).where(
                DatasetMetadataModel.engagement_id == engagement_id,
                DatasetMetadataModel.dataset_key == dataset_key,
            )
        )
        model = result.scalars().first()
        return _to_entity(model) if model else None

    async def list_for_engagement(self, engagement_id: str) -> list[DatasetMetadata]:
        result = await self._session.execute(
            select(DatasetMetadataModel).where(DatasetMetadataModel.engagement_id == engagement_id)
        )
        return [_to_entity(m) for m in result.scalars().all()]

    async def upsert(self, metadata: DatasetMetadata) -> DatasetMetadata:
        existing = await self.get(
            engagement_id=metadata.engagement_id, dataset_key=metadata.dataset_key
        )
        if existing is None:
            model = DatasetMetadataModel(
                id=uuid.UUID(metadata.id),
                engagement_id=uuid.UUID(metadata.engagement_id),
                dataset_key=metadata.dataset_key,
                owner=metadata.owner,
                description=metadata.description,
                tags=list(metadata.tags),
            )
            self._session.add(model)
        else:
            result = await self._session.execute(
                select(DatasetMetadataModel).where(DatasetMetadataModel.id == existing.id)
            )
            model = result.scalar_one()
            model.owner = metadata.owner
            model.description = metadata.description
            model.tags = list(metadata.tags)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_entity(model)


def _to_entity(model: DatasetMetadataModel) -> DatasetMetadata:
    tags = model.tags
    if isinstance(tags, str):
        tags = json.loads(tags)
    return DatasetMetadata(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        dataset_key=model.dataset_key,
        owner=model.owner,
        description=model.description,
        tags=list(tags or []),
        updated_at=model.updated_at,
    )
