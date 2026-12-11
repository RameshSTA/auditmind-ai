""" "Ask the engagement" governed templates — the Genie pattern, with audit
discipline.

Every template is a fixed, code-reviewed ``SELECT`` with named ``:param``
placeholders, engagement-scoped, with no user input anywhere in the SQL
text. The executor refuses anything that does not start with ``SELECT``.
Numbers are computed by the SQL, never by a model: ``verbalise`` only turns
the returned rows into a fixed sentence, so the answer cannot invent a
figure the query did not produce. A question that matches no template is
not routed — an unanswered question is better than an answer from the
wrong data.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AskTemplate:
    key: str
    name: str
    description: str
    sql: str
    keywords: tuple[str, ...]
    citation_id_column: str | None = None


_ASK_TEMPLATES: dict[str, AskTemplate] = {
    "findings_by_status": AskTemplate(
        key="findings_by_status",
        name="Findings by status",
        description="Finding counts by status and severity.",
        sql=(
            "SELECT status, severity, COUNT(*) AS finding_count "
            "FROM reporting.findings WHERE engagement_id = :engagement_id "
            "GROUP BY status, severity ORDER BY finding_count DESC"
        ),
        keywords=("finding", "findings", "sign-off", "signoff", "confirmed", "rejected"),
        citation_id_column=None,
    ),
    "documents_by_status": AskTemplate(
        key="documents_by_status",
        name="Documents by status",
        description="Evidence document counts by ingestion status.",
        sql=(
            "SELECT status, COUNT(*) AS document_count "
            "FROM ingestion.documents WHERE engagement_id = :engagement_id "
            "GROUP BY status ORDER BY document_count DESC"
        ),
        keywords=("document", "documents", "evidence", "upload", "uploads", "parsed", "failed"),
    ),
    "anomalies_by_severity": AskTemplate(
        key="anomalies_by_severity",
        name="Anomalies by severity",
        description="Anomaly counts by type, severity and status.",
        sql=(
            "SELECT anomaly_type, severity, status, COUNT(*) AS anomaly_count "
            "FROM risk.anomalies WHERE engagement_id = :engagement_id "
            "GROUP BY anomaly_type, severity, status ORDER BY anomaly_count DESC"
        ),
        keywords=("anomal", "anomalies", "anomaly", "severity", "fraud", "flagged", "suspicious"),
    ),
    "transactions_by_source": AskTemplate(
        key="transactions_by_source",
        name="Transactions by source system",
        description="Transaction count and total amount per source system.",
        sql=(
            "SELECT source_system, COUNT(*) AS transaction_count, "
            "SUM(amount) AS total_amount FROM risk.transactions "
            "WHERE engagement_id = :engagement_id "
            "GROUP BY source_system ORDER BY total_amount DESC"
        ),
        keywords=(
            "transaction",
            "transactions",
            "source",
            "source system",
            "import",
            "total amount",
        ),
    ),
    "top_risk_transactions": AskTemplate(
        key="top_risk_transactions",
        name="Top risk transactions",
        description="Highest-scored transactions, with their computed risk score.",
        sql=(
            "SELECT t.id AS transaction_id, t.source_system, t.amount, t.currency, "
            "t.transaction_date, rs.score AS risk_score "
            "FROM risk.transactions t "
            "JOIN risk.risk_scores rs ON rs.subject_id = t.id "
            "AND rs.subject_type = 'transaction' "
            "WHERE t.engagement_id = :engagement_id AND rs.score >= :min_score "
            "ORDER BY rs.score DESC LIMIT :limit"
        ),
        keywords=("risk", "riskiest", "risk score", "top risk", "highest risk", "score above"),
        citation_id_column="transaction_id",
    ),
}


def list_ask_templates() -> list[AskTemplate]:
    return list(_ASK_TEMPLATES.values())


def get_ask_template(key: str) -> AskTemplate | None:
    return _ASK_TEMPLATES.get(key)


def route_question_to_ask_template(question: str) -> AskTemplate | None:
    """Deterministic routing: the template whose keywords overlap the
    question most. A matched keyword scores its word count, so a specific
    phrase outweighs a generic word; ties break by registry order, where
    the most specific templates are listed first."""
    words = question.lower()
    best: AskTemplate | None = None
    best_score = 0
    for template in list_ask_templates():
        score = sum(len(keyword.split()) for keyword in template.keywords if keyword in words)
        if score > best_score:
            best_score = score
            best = template
    return best


def _as_float(value: object) -> float:
    """A row value (int / float / Decimal / numeric string) as a float.
    Anything else counts as zero — a verbalisation never crashes on a
    value shape it did not expect."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: object) -> int:
    return int(_as_float(value))


def verbalise(template: AskTemplate, rows: list[dict[str, object]]) -> str:
    """A fixed template sentence over the SQL rows — the verbalisation a
    model would produce when a live gateway call is available, written
    deterministically here so the answer never claims model words it did
    not get. Every figure comes from ``rows``; an empty result says so."""
    if not rows:
        return (
            f"The {template.name} query returned no rows for this engagement, "
            "so there is nothing to report."
        )
    if template.key == "findings_by_status":
        total = sum(_as_int(r["finding_count"]) for r in rows)
        parts = ", ".join(f"{r['finding_count']} {r['status']} ({r['severity']})" for r in rows)
        return (
            f"This engagement has {total} findings: {parts}. "
            "Counts are computed by SQL over the findings table."
        )
    if template.key == "documents_by_status":
        total = sum(_as_int(r["document_count"]) for r in rows)
        parts = ", ".join(f"{r['document_count']} {r['status']}" for r in rows)
        return (
            f"This engagement has {total} evidence documents: {parts}. "
            "Counts are computed by SQL over the documents table."
        )
    if template.key == "anomalies_by_severity":
        total = sum(_as_int(r["anomaly_count"]) for r in rows)
        worst = rows[0]
        return (
            f"This engagement has {total} anomalies. The largest group is "
            f"{worst['anomaly_count']} {worst['anomaly_type']} anomalies "
            f"({worst['severity']}, {worst['status']}). "
            "Counts are computed by SQL over the anomalies table."
        )
    if template.key == "transactions_by_source":
        total_count = sum(_as_int(r["transaction_count"]) for r in rows)
        total_amount = sum(_as_float(r["total_amount"]) for r in rows)
        top = rows[0]
        return (
            f"This engagement has {total_count} transactions totalling "
            f"{total_amount:,.2f} across {len(rows)} source systems. The largest "
            f"source is {top['source_system']} with {_as_int(top['transaction_count'])} "
            f"transactions totalling {_as_float(top['total_amount']):,.2f}. "
            "Totals are computed by SQL over the transactions table."
        )
    if template.key == "top_risk_transactions":
        top = rows[0]
        return (
            f"The highest-risk transaction is {top['transaction_id']} "
            f"({top['source_system']}, {top['amount']} {top['currency']}, "
            f"risk score {top['risk_score']}). {len(rows)} transactions score "
            "at or above the threshold. Scores are computed by the fraud "
            "ensemble, not by a model."
        )
    return f"The {template.name} query returned {len(rows)} rows."
