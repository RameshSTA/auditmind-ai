"""The query-template registry — the only SQL the query context ever runs.

Every template is a fixed, code-reviewed ``SELECT`` with named ``:param``
placeholders. No template is built from user input, no template contains a
semicolon, and the executor refuses any SQL that does not start with ``SELECT``
(see ``infrastructure/executor.py``) — three independent reasons a browser can
never smuggle free-text SQL through this surface. Adding a template means adding
one entry here with its parameter spec and keywords; the ``ask`` router matches
questions to templates by keyword overlap.
"""

from __future__ import annotations

from auditmind_api.query.domain.entities import QueryTemplate, TemplateParam, TemplateParamType

# Registry order matters: ``route_question_to_template`` breaks ties by order, so
# the most specific templates (top risk) are listed before the generic ones
# (transactions by source). Display order in the UI follows the same order.
_TEMPLATES: dict[str, tuple[QueryTemplate, str]] = {
    "top_risk_transactions": (
        QueryTemplate(
            key="top_risk_transactions",
            name="Top risk transactions",
            description="Highest-scored transactions, with their computed risk score.",
            params=(
                TemplateParam(
                    name="min_score",
                    type=TemplateParamType.NUMBER,
                    description="Minimum risk score (0–100).",
                    default=50.0,
                    minimum=0.0,
                    maximum=100.0,
                ),
                TemplateParam(
                    name="limit",
                    type=TemplateParamType.INTEGER,
                    description="Maximum rows to return.",
                    default=10,
                    minimum=1,
                    maximum=100,
                ),
            ),
            keywords=(
                "risk",
                "riskiest",
                "risk score",
                "risk scores",
                "top risk",
                "highest risk",
                "score",
                "score above",
                "score over",
            ),
        ),
        "SELECT t.id AS transaction_id, t.source_system, t.amount, t.currency, "
        "t.transaction_date, rs.score AS risk_score "
        "FROM risk.transactions t "
        "JOIN risk.risk_scores rs ON rs.subject_id = t.id "
        "AND rs.subject_type = 'transaction' "
        "WHERE t.engagement_id = :engagement_id AND rs.score >= :min_score "
        "ORDER BY rs.score DESC LIMIT :limit",
    ),
    "transactions_by_source": (
        QueryTemplate(
            key="transactions_by_source",
            name="Transactions by source system",
            description="Transaction count and total amount per source system.",
            keywords=(
                "transaction",
                "transactions",
                "source",
                "source system",
                "import",
                "total amount",
                "by source",
            ),
        ),
        "SELECT source_system, COUNT(*) AS transaction_count, "
        "SUM(amount) AS total_amount, MIN(amount) AS min_amount, "
        "MAX(amount) AS max_amount "
        "FROM risk.transactions "
        "WHERE engagement_id = :engagement_id "
        "GROUP BY source_system ORDER BY total_amount DESC",
    ),
    "anomalies_by_severity": (
        QueryTemplate(
            key="anomalies_by_severity",
            name="Anomalies by severity",
            description=(
                "Anomaly counts by type, severity and status, " "optionally filtered to one status."
            ),
            params=(
                TemplateParam(
                    name="status",
                    type=TemplateParamType.STRING,
                    description=(
                        "Anomaly status to filter to "
                        "(open, investigating, resolved); omit for all."
                    ),
                ),
            ),
            keywords=(
                "anomal",
                "anomalies",
                "anomaly",
                "severity",
                "fraud",
                "flagged",
                "suspicious",
                "red flag",
            ),
        ),
        "SELECT anomaly_type, severity, status, COUNT(*) AS anomaly_count "
        "FROM risk.anomalies "
        "WHERE engagement_id = :engagement_id "
        "AND (:status IS NULL OR status = :status) "
        "GROUP BY anomaly_type, severity, status "
        "ORDER BY anomaly_count DESC",
    ),
    "findings_by_status": (
        QueryTemplate(
            key="findings_by_status",
            name="Findings by status",
            description="Finding counts by status and severity.",
            keywords=("finding", "findings", "sign-off", "signoff", "confirmed", "rejected"),
        ),
        "SELECT status, severity, COUNT(*) AS finding_count "
        "FROM reporting.findings "
        "WHERE engagement_id = :engagement_id "
        "GROUP BY status, severity ORDER BY finding_count DESC",
    ),
    "documents_by_status": (
        QueryTemplate(
            key="documents_by_status",
            name="Documents by status",
            description="Evidence document counts by ingestion status.",
            keywords=("document", "documents", "evidence", "upload", "uploads", "parsed", "failed"),
        ),
        "SELECT status, COUNT(*) AS document_count "
        "FROM ingestion.documents "
        "WHERE engagement_id = :engagement_id "
        "GROUP BY status ORDER BY document_count DESC",
    ),
    "chunks_per_document": (
        QueryTemplate(
            key="chunks_per_document",
            name="Chunks per document",
            description="Documents ranked by how many chunks they produced.",
            params=(
                TemplateParam(
                    name="limit",
                    type=TemplateParamType.INTEGER,
                    description="Maximum rows to return.",
                    default=10,
                    minimum=1,
                    maximum=100,
                ),
            ),
            keywords=("chunk", "chunks", "chunked", "chunk count", "largest document"),
        ),
        "SELECT d.original_filename, d.status, COUNT(c.id) AS chunk_count "
        "FROM ingestion.documents d "
        "LEFT JOIN ingestion.chunks c ON c.document_id = d.id "
        "WHERE d.engagement_id = :engagement_id "
        "GROUP BY d.id, d.original_filename, d.status "
        "ORDER BY chunk_count DESC LIMIT :limit",
    ),
}


def get_template(key: str) -> QueryTemplate | None:
    entry = _TEMPLATES.get(key)
    return entry[0] if entry else None


def get_template_sql(key: str) -> str | None:
    entry = _TEMPLATES.get(key)
    return entry[1] if entry else None


def list_templates() -> list[QueryTemplate]:
    return [entry[0] for entry in _TEMPLATES.values()]


def route_question_to_template(question: str) -> QueryTemplate | None:
    """Deterministic routing for the SQL specialist: the template whose keywords
    overlap the question most. A matched keyword scores its word count — a
    specific phrase ("score above") outweighs a generic word ("transactions") —
    and ties break by registry order, where the most specific templates are
    listed first. Returns ``None`` when no keyword matches — the caller then says
    so instead of guessing a template."""
    words = question.lower()
    best: QueryTemplate | None = None
    best_score = 0
    for template in list_templates():
        score = sum(len(keyword.split()) for keyword in template.keywords if keyword in words)
        if score > best_score:
            best_score = score
            best = template
    return best
