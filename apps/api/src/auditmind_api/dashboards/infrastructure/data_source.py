"""Live aggregates for dashboard widgets — raw SQL over the engagement's real
tables. Nothing here is stored: a dashboard re-opened later shows current
numbers, and a shared dashboard shows what the data says now.

Vendor names are normalized the same way the risk feature builder normalizes
them (trimmed, case-folded) so the network agrees with the graph-centrality
signal about what counts as "the same vendor".
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_HEATMAP_SQL = text(
    "SELECT anomaly_type, severity, COUNT(*) AS count "
    "FROM risk.anomalies WHERE engagement_id = :engagement_id "
    "GROUP BY anomaly_type, severity ORDER BY anomaly_type, severity"
)

_VENDOR_NODES_SQL = text(
    "SELECT lower(trim(raw_payload->>'vendor_name')) AS vendor, COUNT(*) AS txn_count "
    "FROM risk.transactions WHERE engagement_id = :engagement_id "
    "AND raw_payload->>'vendor_name' IS NOT NULL "
    "AND trim(raw_payload->>'vendor_name') <> '' "
    "GROUP BY vendor ORDER BY txn_count DESC LIMIT 20"
)

_VENDOR_ANOMALY_COUNTS_SQL = text(
    "SELECT lower(trim(t.raw_payload->>'vendor_name')) AS vendor, "
    "COUNT(DISTINCT a.id) AS anomaly_count "
    "FROM risk.anomalies a JOIN risk.transactions t ON t.id = a.transaction_id "
    "WHERE a.engagement_id = :engagement_id "
    "AND t.raw_payload->>'vendor_name' IS NOT NULL "
    "GROUP BY vendor"
)

_VENDOR_EDGES_SQL = text(
    "SELECT c1.normalized_name AS source, c2.normalized_name AS target, "
    "m1.neo4j_entity_id::text AS shared_entity_id "
    "FROM kg.entity_resolution_map m1 "
    "JOIN kg.entity_candidates c1 ON c1.id = m1.candidate_id "
    "JOIN kg.entity_resolution_map m2 "
    "  ON m2.neo4j_entity_id = m1.neo4j_entity_id AND m2.candidate_id > m1.candidate_id "
    "JOIN kg.entity_candidates c2 ON c2.id = m2.candidate_id "
    "WHERE c1.engagement_id = :engagement_id AND c2.engagement_id = :engagement_id "
    "AND c1.entity_type = 'vendor' AND c2.entity_type = 'vendor'"
)

_TRANSACTIONS_BY_MONTH_SQL = text(
    "SELECT to_char(date_trunc('month', transaction_date), 'YYYY-MM') AS month, "
    "COUNT(*) AS count FROM risk.transactions "
    "WHERE engagement_id = :engagement_id GROUP BY month ORDER BY month"
)

_ANOMALIES_BY_MONTH_SQL = text(
    "SELECT to_char(date_trunc('month', detected_at), 'YYYY-MM') AS month, "
    "COUNT(*) AS count FROM risk.anomalies "
    "WHERE engagement_id = :engagement_id GROUP BY month ORDER BY month"
)

_MEAN_SCORE_BY_MONTH_SQL = text(
    "SELECT to_char(date_trunc('month', computed_at), 'YYYY-MM') AS month, "
    "AVG(score)::float AS mean_score FROM risk.risk_scores "
    "WHERE engagement_id = :engagement_id AND subject_type = 'transaction' "
    "GROUP BY month ORDER BY month"
)

_TOP_FINDINGS_SQL = text(
    "SELECT id::text AS id, title, severity, status FROM reporting.findings "
    "WHERE engagement_id = :engagement_id AND status <> 'rejected' "
    "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
    "WHEN 'medium' THEN 2 ELSE 3 END, created_at DESC LIMIT :limit"
)

# Gold-mart aggregates — the live equivalents of the ETL gold stages
# (etl/sql/gold_findings_by_severity.sql, gold_risk_by_vendor.sql).
_GOLD_FINDINGS_BY_SEVERITY_SQL = text(
    "SELECT severity, COUNT(*) AS finding_count FROM reporting.findings "
    "WHERE engagement_id = :engagement_id AND status <> 'rejected' "
    "GROUP BY severity ORDER BY finding_count DESC"
)

_GOLD_RISK_BY_VENDOR_SQL = text(
    "SELECT lower(trim(raw_payload->>'vendor_name')) AS vendor, "
    "COUNT(*) AS txn_count, ROUND(AVG(amount), 2) AS mean_amount, "
    "MAX(amount) AS max_amount FROM risk.transactions "
    "WHERE engagement_id = :engagement_id "
    "AND raw_payload->>'vendor_name' IS NOT NULL "
    "AND trim(raw_payload->>'vendor_name') <> '' "
    "GROUP BY vendor ORDER BY txn_count DESC LIMIT 20"
)


class PostgresDashboardDataSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def heatmap(self, engagement_id: str) -> list[dict[str, Any]]:
        result = await self._session.execute(_HEATMAP_SQL, {"engagement_id": engagement_id})
        return [
            {"anomaly_type": row[0], "severity": row[1], "count": int(row[2])}
            for row in result.all()
        ]

    async def vendor_network(
        self, engagement_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        nodes_result = await self._session.execute(
            _VENDOR_NODES_SQL, {"engagement_id": engagement_id}
        )
        anomaly_result = await self._session.execute(
            _VENDOR_ANOMALY_COUNTS_SQL, {"engagement_id": engagement_id}
        )
        anomaly_counts = {row[0]: int(row[1]) for row in anomaly_result.all()}
        nodes = [
            {
                "name": row[0],
                "transaction_count": int(row[1]),
                "anomaly_count": anomaly_counts.get(row[0], 0),
            }
            for row in nodes_result.all()
        ]
        edges_result = await self._session.execute(
            _VENDOR_EDGES_SQL, {"engagement_id": engagement_id}
        )
        edges = [
            {"source": row[0], "target": row[1], "shared_entity_id": row[2]}
            for row in edges_result.all()
        ]
        return nodes, edges

    async def trends(self, engagement_id: str) -> list[dict[str, Any]]:
        by_month: dict[str, dict[str, Any]] = {}
        for sql, key in (
            (_TRANSACTIONS_BY_MONTH_SQL, "transaction_count"),
            (_ANOMALIES_BY_MONTH_SQL, "anomaly_count"),
        ):
            result = await self._session.execute(sql, {"engagement_id": engagement_id})
            for month, count in result.all():
                by_month.setdefault(month, {"transaction_count": 0, "anomaly_count": 0})
                by_month[month][key] = int(count)
        scores_result = await self._session.execute(
            _MEAN_SCORE_BY_MONTH_SQL, {"engagement_id": engagement_id}
        )
        mean_by_month = {row[0]: row[1] for row in scores_result.all()}
        return [
            {
                "month": month,
                "transaction_count": values["transaction_count"],
                "anomaly_count": values["anomaly_count"],
                "mean_risk_score": (
                    round(mean_by_month[month], 2) if month in mean_by_month else None
                ),
            }
            for month, values in sorted(by_month.items())
        ]

    async def top_findings(self, engagement_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        result = await self._session.execute(
            _TOP_FINDINGS_SQL, {"engagement_id": engagement_id, "limit": limit}
        )
        return [
            {"id": row[0], "title": row[1], "severity": row[2], "status": row[3]}
            for row in result.all()
        ]

    async def gold_marts(self, engagement_id: str) -> dict[str, list[dict[str, Any]]]:
        findings_result = await self._session.execute(
            _GOLD_FINDINGS_BY_SEVERITY_SQL, {"engagement_id": engagement_id}
        )
        vendor_result = await self._session.execute(
            _GOLD_RISK_BY_VENDOR_SQL, {"engagement_id": engagement_id}
        )
        return {
            "findings_by_severity": [
                {"severity": row[0], "finding_count": int(row[1])} for row in findings_result.all()
            ],
            "risk_by_vendor": [
                {
                    "vendor": row[0],
                    "txn_count": int(row[1]),
                    "mean_amount": float(row[2]) if row[2] is not None else None,
                    "max_amount": float(row[3]) if row[3] is not None else None,
                }
                for row in vendor_result.all()
            ],
        }
