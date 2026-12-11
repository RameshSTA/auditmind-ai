-- gold_findings_by_severity: findings mart for the analytics dashboards.
-- Rejected findings are excluded — a rejected finding is not evidence.
-- Portable Spark SQL / SQLite: GROUP BY + COUNT, no engine-specific functions.
SELECT
    severity,
    COUNT(*) AS finding_count
FROM bronze_findings
WHERE status <> 'rejected'
GROUP BY severity
