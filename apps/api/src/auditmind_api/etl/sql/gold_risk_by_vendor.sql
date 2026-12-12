-- gold_risk_by_vendor: transaction mart — volume and amounts per vendor.
-- Portable Spark SQL / SQLite: GROUP BY + aggregates, no engine-specific functions.
SELECT
    vendor,
    COUNT(*) AS txn_count,
    ROUND(AVG(amount), 2) AS mean_amount,
    MAX(amount) AS max_amount
FROM bronze_transactions
GROUP BY vendor
ORDER BY txn_count DESC
