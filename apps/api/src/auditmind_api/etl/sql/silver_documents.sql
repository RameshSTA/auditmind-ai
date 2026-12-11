-- silver_documents: clean the bronze document projection into silver.
-- Portable Spark SQL / SQLite: plain SELECT, no engine-specific functions.
SELECT
    id,
    title,
    status,
    LENGTH(title) AS title_length
FROM bronze_documents
WHERE status <> 'failed'
