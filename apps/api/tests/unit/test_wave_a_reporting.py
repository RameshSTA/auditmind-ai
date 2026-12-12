"""Wave A unit tests — image-based findings: attaching image evidence
(document + bbox) to a finding, and its rendering in Markdown and PDF
reports. In-memory fakes, no database involved."""

from __future__ import annotations

from datetime import datetime

import pytest

from auditmind_api.reporting.application.pdf_rendering import render_report_pdf
from auditmind_api.reporting.application.services import ReportingService
from auditmind_api.reporting.domain.entities import (
    Finding,
    FindingEvidence,
    FindingSeverity,
    FindingStatus,
    Report,
)
from auditmind_api.shared.errors import ValidationError


class FakeFindingRepository:
    def __init__(self, finding: Finding) -> None:
        self.findings: dict[str, Finding] = {finding.id: finding}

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
        self.findings[finding_id] = Finding(
            id=existing.id,
            engagement_id=existing.engagement_id,
            title=existing.title,
            description=existing.description,
            severity=existing.severity,
            status=status,
            control_id=existing.control_id,
            created_by=existing.created_by,
            created_at=existing.created_at,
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
        return []

    async def next_version_for_engagement(self, engagement_id: str) -> int:
        return 1

    async def set_exported_uri(self, *, report_id: str, exported_uri: str) -> None:
        return None

    async def set_review(self, **kwargs: object) -> object | None:
        return None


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
    def __init__(self, chunk_document: dict[str, tuple[str, str]]) -> None:
        self.chunk_document = chunk_document

    async def get_engagement_id(self, chunk_id: str) -> str | None:
        entry = self.chunk_document.get(chunk_id)
        return entry[0] if entry else None

    async def get_chunk_document(self, chunk_id: str) -> tuple[str, str] | None:
        return self.chunk_document.get(chunk_id)


class FakeAuditTrailRecorder:
    async def record(self, **kwargs: object) -> None:
        return None


BBOX = {"page_number": 1, "x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.4}


def _service() -> tuple[ReportingService, Finding]:
    finding = Finding(
        id="finding-1",
        engagement_id="eng-1",
        title="Duplicate invoice",
        description="The same invoice appears twice.",
        severity=FindingSeverity.HIGH,
        status=FindingStatus.DRAFT,
        created_by="user-1",
        created_at=datetime.now(),
    )
    service = ReportingService(
        FakeFindingRepository(finding),  # type: ignore[arg-type]
        FakeFindingEvidenceRepository(),  # type: ignore[arg-type]
        FakeReportRepository(),  # type: ignore[arg-type]
        FakeChunkLookup({"chunk-1": ("eng-1", "doc-image-1")}),  # type: ignore[arg-type]
        FakeAuditTrailRecorder(),  # type: ignore[arg-type]
        FakeReportFileStorage(),  # type: ignore[arg-type]
    )
    return service, finding


async def test_attach_image_evidence_records_document_and_bbox() -> None:
    service, finding = _service()
    evidence = await service.attach_evidence(
        finding_id=finding.id,
        chunk_id="chunk-1",
        citation_text="Invoice INV-10456 total $2,321.70",
        document_id="doc-image-1",
        bbox=dict(BBOX),
    )
    assert evidence.document_id == "doc-image-1"
    assert evidence.bbox == BBOX


async def test_attach_image_evidence_refuses_wrong_document() -> None:
    service, finding = _service()
    with pytest.raises(ValidationError, match="does not match the document"):
        await service.attach_evidence(
            finding_id=finding.id,
            chunk_id="chunk-1",
            citation_text="Invoice INV-10456",
            document_id="doc-other",
            bbox=dict(BBOX),
        )


async def test_attach_image_evidence_refuses_invalid_bbox() -> None:
    service, finding = _service()
    for bad_bbox in (
        {"page_number": 0, "x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.4},
        {"page_number": 1, "x0": 0.8, "y0": 0.2, "x1": 0.1, "y1": 0.4},
        {"page_number": 1, "x0": -0.1, "y0": 0.2, "x1": 0.8, "y1": 0.4},
        {"page_number": 1, "x0": 0.1, "y0": 0.2, "x1": 0.8},
    ):
        with pytest.raises(ValidationError):
            await service.attach_evidence(
                finding_id=finding.id,
                chunk_id="chunk-1",
                citation_text="Invoice INV-10456",
                document_id="doc-image-1",
                bbox=dict(bad_bbox),
            )


async def test_text_only_evidence_still_works_without_document_or_bbox() -> None:
    service, finding = _service()
    evidence = await service.attach_evidence(
        finding_id=finding.id,
        chunk_id="chunk-1",
        citation_text="A text citation.",
    )
    assert evidence.document_id is None
    assert evidence.bbox is None


def _pdf_text(pdf_bytes: bytes) -> bytes:
    """Decompressed PDF content streams (fpdf2 Flate-compresses them),
    so assertions can read the rendered text."""
    import re
    import zlib

    text = b""
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.DOTALL):
        try:
            text += zlib.decompress(match.group(1))
        except zlib.error:
            text += match.group(1)
    return text


async def test_report_markdown_and_pdf_show_image_evidence() -> None:
    service, finding = _service()
    await service.attach_evidence(
        finding_id=finding.id,
        chunk_id="chunk-1",
        citation_text="Invoice INV-10456 total $2,321.70",
        document_id="doc-image-1",
        bbox=dict(BBOX),
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")
    report = await service.generate_report(engagement_id="eng-1", generated_by="user-1")
    assert "source image document `doc-imag" in report.body_markdown
    assert "page 1, bbox (0.10, 0.20)" in report.body_markdown
    pdf_bytes = await service.get_or_export_report_pdf(report.id)
    assert pdf_bytes[:4] == b"%PDF"
    assert b"source image document doc-imag" in _pdf_text(pdf_bytes)


def test_render_report_pdf_directly_shows_image_evidence_line() -> None:
    finding = Finding(
        id="finding-1",
        engagement_id="eng-1",
        title="Duplicate invoice",
        description="The same invoice appears twice.",
        severity=FindingSeverity.HIGH,
        status=FindingStatus.CONFIRMED,
        created_by="user-1",
        created_at=datetime.now(),
        reviewed_by="reviewer-1",
        reviewed_at=datetime.now(),
    )
    evidence = FindingEvidence(
        id="ev-1",
        finding_id="finding-1",
        engagement_id="eng-1",
        chunk_id="chunk-1",
        citation_text="Invoice INV-10456 total $2,321.70",
        created_at=datetime.now(),
        document_id="doc-image-1",
        bbox=dict(BBOX),
    )
    pdf_bytes = render_report_pdf(
        version=1,
        generated_by="user-1",
        generated_at=datetime.now(),
        findings=[finding],
        evidence_by_finding={"finding-1": [evidence]},
    )
    assert pdf_bytes[:4] == b"%PDF"
    assert b"source image document doc-imag" in _pdf_text(pdf_bytes)
