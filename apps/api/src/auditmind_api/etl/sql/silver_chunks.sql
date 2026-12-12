-- silver_chunks: chunks joined to their document's status; empty chunks dropped.
-- Portable Spark SQL / SQLite: plain SELECT + JOIN, no engine-specific functions.
SELECT
    c.id AS id,
    c.document_id AS document_id,
    c.text_length AS text_length,
    d.status AS document_status
FROM bronze_chunks c
JOIN bronze_documents d ON d.id = c.document_id
WHERE c.text_length > 0
