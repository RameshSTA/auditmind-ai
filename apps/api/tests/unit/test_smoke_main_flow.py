"""End-to-end smoke test for the main user flow — upload -> scan -> finding -> report.

This is the one test that proves the whole product works as a real person uses it, with
no database, no Docker, and no LLM key: it drives the *real* application services
(``IngestionService``, ``RiskService``, ``ReportingService``) and the *real* pure
functions underneath them (text parsing, chunking, the forensic rule engine, the ML
ensemble, Markdown rendering, PDF export) against the *real* checked-in sample dataset
(``sample-data/``) — the same 18 documents and 170 transactions ``make seed-sample``
loads through the API. Only the persistence ports are fakes (in-memory dicts), because
there is no Postgres here; every decision the product makes is made by production code.

What it asserts, in the user's own terms:
  1. Uploading the Meridian invoice finds its text chunked and stored (evidence exists).
  2. Importing all 170 sample transactions succeeds, and the scan flags the planted
     Meridian duplicate payment (INV-10456 / INV-10461, $2,321.70, 3 days apart) plus
     the round-dollar / just-under-$10,000 cluster — i.e. the fraud the dataset plants
     is actually caught, not just "some anomalies".
  3. Risk scoring scores every transaction even with no knowledge graph available
     (the Neo4j-degraded path — there is no Neo4j in this test, by design).
  4. A finding drafted from the duplicate anomaly, with the invoice chunk cited as
     evidence, can be confirmed by a human — and only after confirmation does it
     reach the generated report.
  5. The report downloads as a real PDF (``%PDF`` bytes) containing the finding.

If this test goes red, the core flow a real auditor depends on is broken — treat it
as the release gate, not as one more unit test.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import (
    Chunk,
    Document,
    DocumentStatus,
)
from auditmind_api.ingestion.infrastructure.parsers import default_parser_router
from auditmind_api.reporting.application.exceptions import UnsignedFindingsBlockReportError
from auditmind_api.reporting.application.services import ReportingService
from auditmind_api.reporting.domain.entities import (
    Finding,
    FindingEvidence,
    FindingSeverity,
    FindingStatus,
    Report,
)
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    RiskScore,
    Transaction,
)

REPO_ROOT = Path(__file__).resolve().parents[4]  # tests/unit -> tests -> api -> apps -> repo
SAMPLE_DATA = REPO_ROOT / "sample-data"
ENGAGEMENT_ID = "00000000-0000-0000-0000-0000000000e1"
USER_ID = "dev-auditor"


# --- In-memory fakes for the persistence ports only (no production logic here) ---


class FakeDocumentRepository:
    def __init__(self) -> None:
        self.documents: dict[str, Document] = {}

    async def get_by_hash(self, *, engagement_id: str, sha256_hash: str) -> Document | None:
        return next(
            (
                d
                for d in self.documents.values()
                if d.engagement_id == engagement_id and d.sha256_hash == sha256_hash
            ),
            None,
        )

    async def create(self, document: Document) -> Document:
        self.documents[document.id] = document
        return document

    async def update_status(self, *, document_id: str, status: DocumentStatus) -> None:
        doc = self.documents[document_id]
        self.documents[document_id] = dataclasses.replace(doc, status=status)

    async def get(self, document_id: str) -> Document | None:
        return self.documents.get(document_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Document]:
        return [d for d in self.documents.values() if d.engagement_id == engagement_id]


class FakeChunkRepository:
    def __init__(self) -> None:
        self.chunks: list[Chunk] = []

    async def bulk_create(self, chunks: list[Chunk]) -> None:
        self.chunks.extend(chunks)

    async def list_for_document(self, document_id: str) -> list[Chunk]:
        return [c for c in self.chunks if c.document_id == document_id]


class FakeBlobStorage:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str:
        uri = f"{engagement_id}/{document_id}/{filename}"
        self.files[uri] = content
        return uri

    async def get(self, storage_uri: str) -> bytes:
        return self.files[storage_uri]


class FakeTransactionRepository:
    def __init__(self) -> None:
        self.transactions: dict[str, Transaction] = {}

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        for t in transactions:
            self.transactions[t.id] = t
        return transactions

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        return [t for t in self.transactions.values() if t.engagement_id == engagement_id]


class FakeAnomalyRepository:
    def __init__(self) -> None:
        self.anomalies: dict[str, Anomaly] = {}

    async def bulk_create(self, anomalies: list[Anomaly]) -> list[Anomaly]:
        for a in anomalies:
            self.anomalies[a.id] = a
        return anomalies

    async def list_for_engagement(self, engagement_id: str) -> list[Anomaly]:
        return [a for a in self.anomalies.values() if a.engagement_id == engagement_id]

    async def get(self, anomaly_id: str) -> Anomaly | None:
        return self.anomalies.get(anomaly_id)

    async def list_open_by_type_for_engagement(
        self, *, engagement_id: str, anomaly_type: AnomalyType
    ) -> list[Anomaly]:
        return [
            a
            for a in self.anomalies.values()
            if a.engagement_id == engagement_id
            and a.anomaly_type == anomaly_type
            and a.status == AnomalyStatus.OPEN
        ]

    async def update_status(
        self, *, anomaly_id: str, status: AnomalyStatus, disposition: str | None = None
    ) -> None:
        existing = self.anomalies[anomaly_id]
        self.anomalies[anomaly_id] = dataclasses.replace(existing, status=status)


class FakeRiskScoreRepository:
    def __init__(self) -> None:
        self.scores: dict[tuple[str, str, str], RiskScore] = {}

    async def bulk_upsert(self, scores: list[RiskScore]) -> list[RiskScore]:
        for s in scores:
            self.scores[(s.subject_type, s.subject_id, s.score_version)] = s
        return scores

    async def list_for_engagement(self, engagement_id: str) -> list[RiskScore]:
        return [s for s in self.scores.values() if s.engagement_id == engagement_id]

    async def get(self, score_id: str) -> RiskScore | None:
        for s in self.scores.values():
            if s.id == score_id:
                return s
        return None


class NoGraphCentralitySource:
    """No knowledge graph available — the degraded path a real deployment hits when
    Neo4j is down or vendor resolution never ran. Scoring must still work."""

    async def get_vendor_transaction_counts(self, *, engagement_id: str) -> dict[str, int]:
        return {}


class FakeAuditTrailRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None:
        self.events.append(
            {
                "engagement_id": engagement_id,
                "actor_id": actor_id,
                "action": action,
                "subject_type": subject_type,
                "subject_id": subject_id,
            }
        )


class FakeFindingRepository:
    def __init__(self) -> None:
        self.findings: dict[str, Finding] = {}

    async def create(self, finding: Finding) -> Finding:
        self.findings[finding.id] = finding
        return finding

    async def get(self, finding_id: str) -> Finding | None:
        return self.findings.get(finding_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Finding]:
        return [f for f in self.findings.values() if f.engagement_id == engagement_id]

    async def list_confirmed_for_engagement(self, engagement_id: str) -> list[Finding]:
        return [
            f
            for f in self.findings.values()
            if f.engagement_id == engagement_id and f.status == FindingStatus.CONFIRMED
        ]

    async def update_disposition(
        self,
        *,
        finding_id: str,
        status: FindingStatus,
        reviewed_by: str,
        reviewed_at: datetime,
        disposition_reason: str | None,
    ) -> None:
        existing = self.findings[finding_id]
        self.findings[finding_id] = dataclasses.replace(
            existing,
            status=status,
            disposition_reason=disposition_reason,
            reviewed_by=reviewed_by,
            reviewed_at=reviewed_at,
        )


class FakeFindingEvidenceRepository:
    def __init__(self) -> None:
        self.evidence: list[FindingEvidence] = []

    async def create(self, evidence: FindingEvidence) -> FindingEvidence:
        self.evidence.append(evidence)
        return evidence

    async def list_for_finding(self, finding_id: str) -> list[FindingEvidence]:
        return [e for e in self.evidence if e.finding_id == finding_id]


class FakeReportRepository:
    def __init__(self) -> None:
        self.reports: dict[str, Report] = {}

    async def create(self, report: Report) -> Report:
        self.reports[report.id] = report
        return report

    async def get(self, report_id: str) -> Report | None:
        return self.reports.get(report_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Report]:
        return [r for r in self.reports.values() if r.engagement_id == engagement_id]

    async def next_version_for_engagement(self, engagement_id: str) -> int:
        existing = [r for r in self.reports.values() if r.engagement_id == engagement_id]
        return (max((r.version for r in existing), default=0)) + 1

    async def set_exported_uri(self, *, report_id: str, exported_uri: str) -> None:
        existing = self.reports[report_id]
        self.reports[report_id] = dataclasses.replace(existing, exported_uri=exported_uri)


class FakeReportFileStorage:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def put(self, *, engagement_id: str, report_id: str, content: bytes) -> str:
        uri = f"{engagement_id}/{report_id}.pdf"
        self.files[uri] = content
        return uri

    async def get(self, storage_uri: str) -> bytes:
        return self.files[storage_uri]


class FakeChunkLookup:
    def __init__(self, engagement_by_chunk: dict[str, str]) -> None:
        self.engagement_by_chunk = engagement_by_chunk

    async def get_engagement_id(self, chunk_id: str) -> str | None:
        return self.engagement_by_chunk.get(chunk_id)


def _sample_transaction_records() -> list[dict[str, Any]]:
    """The checked-in sample transactions, converted to the typed shape the service's
    interface layer builds from a real import (Decimal amounts, date objects)."""
    raw = json.loads((SAMPLE_DATA / "transactions.json").read_text())["transactions"]
    return [
        {
            "amount": Decimal(str(record["amount"])),
            "currency": record["currency"],
            "source_system": record["source_system"],
            "transaction_date": date.fromisoformat(record["transaction_date"]),
            "raw_payload": record,
        }
        for record in raw
    ]


async def test_main_flow_upload_scan_finding_report() -> None:
    chunk_repo = FakeChunkRepository()
    ingestion = IngestionService(
        document_repository=FakeDocumentRepository(),
        chunk_repository=chunk_repo,
        blob_storage=FakeBlobStorage(),
        parser_router=default_parser_router(),
    )
    transaction_repo = FakeTransactionRepository()
    anomaly_repo = FakeAnomalyRepository()
    risk = RiskService(
        transaction_repository=transaction_repo,
        anomaly_repository=anomaly_repo,
        audit_recorder=FakeAuditTrailRecorder(),
        risk_score_repository=FakeRiskScoreRepository(),
        vendor_centrality_source=NoGraphCentralitySource(),
    )
    finding_repo = FakeFindingRepository()
    evidence_repo = FakeFindingEvidenceRepository()
    report_repo = FakeReportRepository()
    chunk_lookup = FakeChunkLookup({})
    reporting = ReportingService(
        finding_repository=finding_repo,
        evidence_repository=evidence_repo,
        report_repository=report_repo,
        chunk_lookup=chunk_lookup,
        audit_recorder=FakeAuditTrailRecorder(),
        report_file_storage=FakeReportFileStorage(),
    )

    # 1. Upload — the real Meridian invoice from the sample dataset.
    invoice_path = SAMPLE_DATA / "documents" / "invoice-meridian-logistics-inv-10456.txt"
    invoice_bytes = invoice_path.read_bytes()
    document = await ingestion.ingest_document(
        engagement_id=ENGAGEMENT_ID,
        filename="invoice-meridian-logistics-inv-10456.txt",
        content=invoice_bytes,
        mime_type="text/plain",
        ingested_by=USER_ID,
    )
    chunks = await ingestion.list_chunks(document.id)
    assert document.status == DocumentStatus.PARSED
    assert len(chunks) >= 1
    assert any("meridian" in c.text.lower() for c in chunks)
    # Evidence lookup must resolve the chunk to this engagement for citations.
    chunk_lookup.engagement_by_chunk.update({c.id: ENGAGEMENT_ID for c in chunks})

    # 2. Import + scan — all 170 sample transactions, every one checked (not a sample).
    imported = await risk.import_transactions(
        engagement_id=ENGAGEMENT_ID,
        records=_sample_transaction_records(),
        created_by=USER_ID,
    )
    assert len(imported) == 170
    anomalies = await risk.scan_for_anomalies(engagement_id=ENGAGEMENT_ID)
    assert len(anomalies) >= 2
    by_type = {a.anomaly_type for a in anomalies}
    assert AnomalyType.DUPLICATE_PAYMENT in by_type
    assert AnomalyType.THRESHOLD_STRUCTURING in by_type or AnomalyType.ROUND_DOLLAR in by_type
    duplicate = next(a for a in anomalies if a.anomaly_type == AnomalyType.DUPLICATE_PAYMENT)
    assert duplicate.details["amount"] == "2321.7"
    assert duplicate.details["days_apart"] == 3
    assert duplicate.severity in (AnomalySeverity.MEDIUM, AnomalySeverity.HIGH)

    # 3. Risk scoring — every transaction scored, with no knowledge graph available.
    scores = await risk.compute_risk_scores(engagement_id=ENGAGEMENT_ID)
    assert len(scores) == 170
    duplicate_score = next(s for s in scores if s.subject_id == duplicate.transaction_id)
    assert duplicate_score.score > 0

    # 4. Finding — drafted from the flagged duplicate, evidence cited, human confirms.
    finding = await reporting.create_finding(
        engagement_id=ENGAGEMENT_ID,
        title="Duplicate payment — Meridian Logistics INV-10461",
        description=(
            "INV-10461 ($2,321.70, 12 Feb 2026) repeats INV-10456 for the same "
            "shipment and amount 3 days earlier. Confirm the duplicate before recovery."
        ),
        severity=FindingSeverity.HIGH,
        created_by=USER_ID,
    )
    assert finding.status == FindingStatus.DRAFT
    await reporting.attach_evidence(
        finding_id=finding.id,
        chunk_id=chunks[0].id,
        citation_text=chunks[0].text[:280],
    )
    # A draft must NOT reach a report: generating now is blocked with a 409
    # naming the unsigned finding, rather than silently producing an empty
    # report that hides the item still awaiting a decision.
    with pytest.raises(UnsignedFindingsBlockReportError) as blocked:
        await reporting.generate_report(engagement_id=ENGAGEMENT_ID, generated_by=USER_ID)
    assert blocked.value.unsigned_findings == [
        {
            "id": finding.id,
            "title": "Duplicate payment — Meridian Logistics INV-10461",
            "severity": "high",
            "status": "draft",
        }
    ]
    # Four-eyes: the finding's author cannot confirm it — a second reviewer must.
    confirmed = await reporting.confirm_finding(finding_id=finding.id, reviewed_by="dev-reviewer")
    assert confirmed.status == FindingStatus.CONFIRMED

    # 5. Report — the confirmed finding is in it, and it downloads as a real PDF.
    report = await reporting.generate_report(engagement_id=ENGAGEMENT_ID, generated_by=USER_ID)
    assert report.finding_ids == (finding.id,)
    assert "Duplicate payment" in report.body_markdown
    assert "INV-10461" in report.body_markdown
    assert "## Limitations" in report.body_markdown
    assert "Confirmed by dev-reviewer on" in report.body_markdown
    pdf_bytes = await reporting.get_or_export_report_pdf(report.id)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000
