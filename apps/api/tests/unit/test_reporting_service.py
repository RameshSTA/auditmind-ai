"""Unit tests for ReportingService (application layer) — against in-memory fakes, no
database involved."""

from __future__ import annotations

import io
import uuid
from datetime import datetime

import pytest

from auditmind_api.reporting.application.exceptions import (
    ChunkEngagementMismatchError,
    ChunkNotFoundError,
    InvalidFindingTransitionError,
    MissingDispositionReasonError,
    UnsignedFindingsBlockReportError,
)
from auditmind_api.reporting.application.services import ReportingService
from auditmind_api.reporting.domain.entities import (
    Finding,
    FindingEvidence,
    FindingSeverity,
    FindingStatus,
    Report,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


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
        return [r for r in self.reports.values() if r.engagement_id == engagement_id]

    async def next_version_for_engagement(self, engagement_id: str) -> int:
        existing = [r for r in self.reports.values() if r.engagement_id == engagement_id]
        return (max((r.version for r in existing), default=0)) + 1

    async def set_exported_uri(self, *, report_id: str, exported_uri: str) -> None:
        existing = self.reports[report_id]
        self.reports[report_id] = Report(
            id=existing.id,
            engagement_id=existing.engagement_id,
            version=existing.version,
            generated_by=existing.generated_by,
            generated_at=existing.generated_at,
            finding_ids=existing.finding_ids,
            body_markdown=existing.body_markdown,
            exported_uri=exported_uri,
        )

    async def set_review(self, *, report_id: str, status: str, reviewed_by: str) -> Report | None:
        existing = self.reports.get(report_id)
        if existing is None:
            return None
        updated = Report(
            id=existing.id,
            engagement_id=existing.engagement_id,
            version=existing.version,
            generated_by=existing.generated_by,
            generated_at=existing.generated_at,
            finding_ids=existing.finding_ids,
            body_markdown=existing.body_markdown,
            exported_uri=existing.exported_uri,
            status=status,
            reviewed_by=reviewed_by,
            reviewed_at=datetime.now(),
        )
        self.reports[report_id] = updated
        return updated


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
    def __init__(self, engagement_by_chunk: dict[str, str] | None = None) -> None:
        self.engagement_by_chunk = engagement_by_chunk or {}

    async def get_engagement_id(self, chunk_id: str) -> str | None:
        return self.engagement_by_chunk.get(chunk_id)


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
                "before_state": before_state,
                "after_state": after_state,
            }
        )


class FakeEvalSummaryLookup:
    """A canned ``EvalSummaryLookup`` — returns the configured summary (or
    ``None`` for "no standing run yet")."""

    def __init__(self, summary: dict[str, object] | None) -> None:
        self.summary = summary

    async def get_latest_eval_summary(self, engagement_id: str) -> dict[str, object] | None:
        return self.summary


_STANDING_SUMMARY: dict[str, object] = {
    "run_id": "eval-1",
    "created_at": "2026-12-03T10:00:00+00:00",
    "case_count": 6,
    "pass_count": 6,
    "aggregate": {
        "eval_kind": "standing",
        "answer_available": True,
        "by_query_type": {
            "exact_number": {
                "retrieval_recall": 1.0,
                "mean_citation_accuracy": 1.0,
            },
            "conceptual": {
                "retrieval_recall": 1.0,
                "mean_citation_accuracy": 1.0,
            },
        },
        "rule_metrics": {
            "labels_available": True,
            "rules": [
                {
                    "rule": "duplicate_payment",
                    "precision": 1.0,
                    "recall": 0.5,
                    "definitional": False,
                },
                {
                    "rule": "threshold_structuring",
                    "precision": 6 / 11,
                    "recall": 1.0,
                    "definitional": False,
                },
                {
                    "rule": "round_dollar",
                    "precision": 1.0,
                    "recall": 1.0,
                    "definitional": True,
                },
            ],
            "benford_fired": True,
            "benford_mad": 0.04259423383041825,
        },
    },
}


@pytest.fixture
def finding_repo() -> FakeFindingRepository:
    return FakeFindingRepository()


@pytest.fixture
def evidence_repo() -> FakeFindingEvidenceRepository:
    return FakeFindingEvidenceRepository()


@pytest.fixture
def report_repo() -> FakeReportRepository:
    return FakeReportRepository()


def make_service(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
    chunk_lookup: FakeChunkLookup | None = None,
    audit_recorder: FakeAuditTrailRecorder | None = None,
    report_file_storage: FakeReportFileStorage | None = None,
    eval_summary_lookup: FakeEvalSummaryLookup | None = None,
) -> ReportingService:
    return ReportingService(
        finding_repository=finding_repo,
        evidence_repository=evidence_repo,
        report_repository=report_repo,
        chunk_lookup=chunk_lookup or FakeChunkLookup(),
        audit_recorder=audit_recorder or FakeAuditTrailRecorder(),
        report_file_storage=report_file_storage or FakeReportFileStorage(),
        eval_summary_lookup=eval_summary_lookup,
    )


async def test_create_finding_starts_as_draft(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)

    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Unapproved vendor payment",
        description="Payment issued without matching PO.",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )

    assert finding.status == FindingStatus.DRAFT
    assert finding.engagement_id == "eng-1"
    assert finding.reviewed_by is None


@pytest.mark.parametrize("title,description", [("", "d"), ("   ", "d"), ("t", ""), ("t", "  \n ")])
async def test_create_finding_rejects_blank_title_or_description(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
    title: str,
    description: str,
) -> None:
    """A whitespace-only title/description passes the HTTP schema's
    ``min_length=1`` and the agent path has no schema at all — the service is
    the guard, so a blank finding never reaches a report as an empty heading."""
    service = make_service(finding_repo, evidence_repo, report_repo)

    with pytest.raises(ValidationError):
        await service.create_finding(
            engagement_id="eng-1",
            title=title,
            description=description,
            severity=FindingSeverity.LOW,
            created_by="user-1",
        )

    assert finding_repo.findings == {}


async def test_attach_evidence_succeeds_when_chunk_belongs_to_the_findings_engagement(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    chunk_lookup = FakeChunkLookup({"chunk-1": "eng-1"})
    service = make_service(finding_repo, evidence_repo, report_repo, chunk_lookup)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    evidence = await service.attach_evidence(
        finding_id=finding.id, chunk_id="chunk-1", citation_text="see clause 4.2"
    )

    assert evidence.finding_id == finding.id
    assert evidence.engagement_id == "eng-1"
    assert len(evidence_repo.evidence) == 1


async def test_attach_evidence_rejects_blank_citation_text(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    chunk_lookup = FakeChunkLookup({"chunk-1": "eng-1"})
    service = make_service(finding_repo, evidence_repo, report_repo, chunk_lookup)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    with pytest.raises(ValidationError):
        await service.attach_evidence(
            finding_id=finding.id, chunk_id="chunk-1", citation_text="   \n "
        )

    assert evidence_repo.evidence == []


async def test_attach_evidence_raises_when_chunk_does_not_exist(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo, FakeChunkLookup({}))
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    with pytest.raises(ChunkNotFoundError):
        await service.attach_evidence(
            finding_id=finding.id, chunk_id="missing-chunk", citation_text="x"
        )


async def test_attach_evidence_raises_when_chunk_belongs_to_a_different_engagement(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    """The scenario ``ChunkLookup``'s docstring describes: a user who is a member of both
    engagements citing a chunk from engagement 2 on a finding that belongs to engagement 1. Row-
    Level Security alone would not catch this — both reads are individually authorized — so the
    application layer must reject it explicitly."""
    chunk_lookup = FakeChunkLookup({"chunk-from-eng-2": "eng-2"})
    service = make_service(finding_repo, evidence_repo, report_repo, chunk_lookup)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    with pytest.raises(ChunkEngagementMismatchError):
        await service.attach_evidence(
            finding_id=finding.id, chunk_id="chunk-from-eng-2", citation_text="x"
        )
    assert evidence_repo.evidence == []


async def test_confirm_finding_transitions_draft_to_confirmed(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    confirmed = await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    assert confirmed.status == FindingStatus.CONFIRMED
    assert confirmed.reviewed_by == "reviewer-1"
    assert confirmed.reviewed_at is not None


async def test_confirm_finding_records_an_audit_trail_event(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    """AC-04's append-only history exists to reconstruct exactly this: who dispositioned a
    finding, when, and what it looked like before — proving the wiring actually happens, not just
    that the port exists unused."""
    audit_recorder = FakeAuditTrailRecorder()
    service = make_service(finding_repo, evidence_repo, report_repo, audit_recorder=audit_recorder)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    assert len(audit_recorder.events) == 1
    event = audit_recorder.events[0]
    assert event["engagement_id"] == "eng-1"
    assert event["actor_id"] == "reviewer-1"
    assert event["action"] == "finding.confirmed"
    assert event["subject_id"] == finding.id
    assert event["before_state"] == {"status": "draft"}


async def test_confirm_finding_raises_when_finding_already_dispositioned(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    with pytest.raises(InvalidFindingTransitionError):
        await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-2")


async def test_confirm_finding_rejects_its_own_author_four_eyes(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    with pytest.raises(ValidationError):
        await service.confirm_finding(finding_id=finding.id, reviewed_by="user-1")
    with pytest.raises(ValidationError):
        await service.reject_finding(
            finding_id=finding.id, reviewed_by="user-1", disposition_reason="no"
        )
    confirmed = await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")
    assert confirmed.status == FindingStatus.CONFIRMED


async def test_reject_finding_requires_a_non_empty_reason(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    with pytest.raises(MissingDispositionReasonError):
        await service.reject_finding(
            finding_id=finding.id, reviewed_by="reviewer-1", disposition_reason="   "
        )

    # Rejected only via a genuinely-empty (whitespace-only) reason — the finding must still be
    # sitting untouched in draft, not partially dispositioned.
    still_draft = await finding_repo.get(finding.id)
    assert still_draft is not None
    assert still_draft.status == FindingStatus.DRAFT


async def test_reject_finding_records_the_reason(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="t",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )

    rejected = await service.reject_finding(
        finding_id=finding.id,
        reviewed_by="reviewer-1",
        disposition_reason="Not supported by the underlying contract terms.",
    )

    assert rejected.status == FindingStatus.REJECTED
    assert rejected.disposition_reason == "Not supported by the underlying contract terms."


async def test_generate_report_blocked_while_a_draft_finding_exists(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    draft = await service.create_finding(
        engagement_id="eng-1",
        title="draft",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    to_confirm = await service.create_finding(
        engagement_id="eng-1",
        title="confirmed",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=to_confirm.id, reviewed_by="reviewer-1")

    # The draft blocks generation even though a confirmed finding exists —
    # a report must never silently drop the item the auditor still owes a
    # decision on.
    with pytest.raises(UnsignedFindingsBlockReportError) as exc_info:
        await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")
    error = exc_info.value
    assert error.status_code == 409
    assert error.unsigned_findings == [
        {
            "id": draft.id,
            "title": "draft",
            "severity": "low",
            "status": "draft",
        }
    ]
    assert "draft" in error.detail
    assert len(report_repo.reports) == 0


async def test_generate_report_proceeds_once_draft_is_rejected(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    draft = await service.create_finding(
        engagement_id="eng-1",
        title="draft",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    to_confirm = await service.create_finding(
        engagement_id="eng-1",
        title="confirmed",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    to_reject = await service.create_finding(
        engagement_id="eng-1",
        title="rejected",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    confirmed = await service.confirm_finding(finding_id=to_confirm.id, reviewed_by="reviewer-1")
    await service.reject_finding(
        finding_id=to_reject.id, reviewed_by="reviewer-1", disposition_reason="not supported"
    )
    # A rejected finding was dispositioned, so it does not block — but the
    # still-draft one does, until it too is dispositioned.
    with pytest.raises(UnsignedFindingsBlockReportError):
        await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")
    await service.reject_finding(
        finding_id=draft.id, reviewed_by="reviewer-1", disposition_reason="duplicate of confirmed"
    )

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert report.finding_ids == (confirmed.id,)
    assert draft.id not in report.finding_ids
    assert to_reject.id not in report.finding_ids


async def test_generate_report_renders_evidence_cited_markdown(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    chunk_lookup = FakeChunkLookup({"chunk-1": "eng-1"})
    service = make_service(finding_repo, evidence_repo, report_repo, chunk_lookup)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="Acme Supplies was paid twice for invoice #4471.",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
        control_id="AP-14",
    )
    await service.attach_evidence(
        finding_id=finding.id, chunk_id="chunk-1", citation_text="Invoice #4471 paid twice."
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "Duplicate vendor payment" in report.body_markdown
    assert "[HIGH]" in report.body_markdown
    assert "AP-14" in report.body_markdown
    assert "Invoice #4471 paid twice." in report.body_markdown
    assert "1 confirmed finding(s)" in report.body_markdown


async def test_get_or_export_report_pdf_generates_once_and_caches_the_uri(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    chunk_lookup = FakeChunkLookup({"chunk-1": "eng-1"})
    file_storage = FakeReportFileStorage()
    service = make_service(
        finding_repo, evidence_repo, report_repo, chunk_lookup, report_file_storage=file_storage
    )
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="Acme Supplies was paid twice for invoice #4471.",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
        control_id="AP-14",
    )
    await service.attach_evidence(
        finding_id=finding.id, chunk_id="chunk-1", citation_text="Invoice #4471 paid twice."
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")
    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")
    assert report.exported_uri is None  # never fabricated at generation time

    pdf_bytes = await service.get_or_export_report_pdf(report.id)

    assert pdf_bytes.startswith(b"%PDF")
    refetched = await service.get_report(report.id)
    assert refetched.exported_uri is not None

    # Second call serves the cached bytes rather than rendering (and re-storing) again.
    second_call_bytes = await service.get_or_export_report_pdf(report.id)
    assert second_call_bytes == pdf_bytes
    assert len(file_storage.files) == 1


async def test_generate_report_renders_limitations_and_disposition_history(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="Acme Supplies was paid twice for invoice #4471.",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "Confirmed by reviewer-1 on" in report.body_markdown
    assert "## Limitations" in report.body_markdown
    assert "unreliable under ~1,000 records" in report.body_markdown
    assert "sample, not the full population" in report.body_markdown
    assert "correlational signals" in report.body_markdown
    assert "not a clearance" in report.body_markdown


async def test_generate_report_records_report_generated_audit_event(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    audit_recorder = FakeAuditTrailRecorder()
    service = make_service(finding_repo, evidence_repo, report_repo, audit_recorder=audit_recorder)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="d",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    generated = [
        event for event in audit_recorder.events if event["action"] == "reporting.report_generated"
    ]
    assert len(generated) == 1
    assert generated[0]["subject_id"] == report.id
    assert generated[0]["after_state"] == {
        "version": 1,
        "finding_count": 1,
        "finding_ids": [finding.id],
    }


async def test_generate_report_limitations_cite_sample_size_from_eval_summary(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    summary = {
        "run_id": "eval-1",
        "created_at": "2026-12-03T10:00:00+00:00",
        "case_count": 6,
        "pass_count": 6,
        "aggregate": {
            "rule_metrics": {
                "transaction_count": 170,
                "benford_sample_size": 170,
                "rules": [],
                "benford_fired": True,
                "benford_mad": 0.0432,
            }
        },
    }
    service = make_service(
        finding_repo,
        evidence_repo,
        report_repo,
        eval_summary_lookup=FakeEvalSummaryLookup(summary),
    )
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="d",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "170 labelled transactions" in report.body_markdown
    assert "(n=170)" in report.body_markdown


async def test_report_pdf_carries_eval_limitations_and_disposition(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    from pypdf import PdfReader

    service = make_service(
        finding_repo,
        evidence_repo,
        report_repo,
        eval_summary_lookup=FakeEvalSummaryLookup(_STANDING_SUMMARY),
    )
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="Acme Supplies was paid twice for invoice #4471.",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")
    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    pdf_bytes = await service.get_or_export_report_pdf(report.id)

    reader = PdfReader(io.BytesIO(pdf_bytes))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    assert "AI evaluation" in text
    assert "duplicate payment: precision 1.00, recall 0.50" in text
    assert "Limitations" in text
    assert "unreliable under ~1,000 records" in text
    assert "Confirmed by reviewer-1 on" in text


async def test_generate_report_labels_findings_with_no_evidence_rather_than_fabricating_any(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Unsupported observation",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "**Evidence:** none attached." in report.body_markdown


async def test_generate_report_with_no_confirmed_findings_says_so_plainly(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "No findings had been confirmed" in report.body_markdown


async def test_generate_report_versions_increment_per_engagement(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)

    first = await service.generate_report(engagement_id="eng-1", generated_by="u")
    second = await service.generate_report(engagement_id="eng-1", generated_by="u")
    other_engagement_first = await service.generate_report(engagement_id="eng-2", generated_by="u")

    assert first.version == 1
    assert second.version == 2
    assert other_engagement_first.version == 1  # a separate engagement's own sequence


async def test_get_finding_raises_not_found_for_unknown_id(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)

    with pytest.raises(NotFoundError):
        await service.get_finding(str(uuid.uuid4()))


async def test_list_findings_scoped_to_the_requested_engagement_only(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)
    await service.create_finding(
        engagement_id="eng-1",
        title="a",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="u",
    )
    await service.create_finding(
        engagement_id="eng-2",
        title="b",
        description="d",
        severity=FindingSeverity.LOW,
        created_by="u",
    )

    result = await service.list_findings("eng-1")

    assert len(result) == 1
    assert result[0].engagement_id == "eng-1"


async def test_generate_report_includes_latest_eval_numbers(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(
        finding_repo,
        evidence_repo,
        report_repo,
        eval_summary_lookup=FakeEvalSummaryLookup(_STANDING_SUMMARY),
    )
    finding = await service.create_finding(
        engagement_id="eng-1",
        title="Duplicate vendor payment",
        description="d",
        severity=FindingSeverity.HIGH,
        created_by="user-1",
    )
    await service.confirm_finding(finding_id=finding.id, reviewed_by="reviewer-1")

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "## AI evaluation" in report.body_markdown
    assert "2026-12-03T10:00:00+00:00" in report.body_markdown
    assert "duplicate payment: precision 1.00, recall 0.50" in report.body_markdown
    assert "threshold structuring: precision 0.55, recall 1.00" in report.body_markdown
    assert "round dollar: precision 1.00, recall 1.00 (definitional" in report.body_markdown
    assert "Benford deviation: fired (MAD 0.04259423383041825)" in report.body_markdown
    assert "Q&A retrieval recall (exact_number): 1.00" in report.body_markdown
    assert "Q&A retrieval recall (conceptual): 1.00" in report.body_markdown
    assert "6 of 6 Q&A cases passed" in report.body_markdown


async def test_generate_report_without_eval_run_says_so_honestly(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(
        finding_repo,
        evidence_repo,
        report_repo,
        eval_summary_lookup=FakeEvalSummaryLookup(None),
    )

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "## AI evaluation" in report.body_markdown
    assert "No standing AI evaluation has been run" in report.body_markdown
    # A report with no confirmed findings still carries the eval section.
    assert "No findings had been confirmed" in report.body_markdown


async def test_generate_report_without_eval_lookup_says_unavailable(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    service = make_service(finding_repo, evidence_repo, report_repo)

    report = await service.generate_report(engagement_id="eng-1", generated_by="reviewer-1")

    assert "## AI evaluation" in report.body_markdown
    assert "not available in this deployment" in report.body_markdown


async def test_create_finding_records_the_drafting_model_and_cost(
    finding_repo: FakeFindingRepository,
    evidence_repo: FakeFindingEvidenceRepository,
    report_repo: FakeReportRepository,
) -> None:
    """Wave 1 cost attribution: an agent-drafted finding carries the serving model alias,
    that single call's priced cost, and the fallback flag — while a manual finding carries
    none of them."""
    service = make_service(finding_repo, evidence_repo, report_repo)
    finding = await service.create_finding(
        engagement_id="e1",
        title="Duplicate Meridian invoices",
        description="INV-10456 and INV-10461 are the same $2,321.70 charge.",
        severity=FindingSeverity.HIGH,
        created_by="u1",
        ai_model_alias="audit-cheap",
        ai_cost_usd=0.00012,
        ai_fallback_used=True,
    )
    assert finding.ai_model_alias == "audit-cheap"
    assert finding.ai_cost_usd == 0.00012
    assert finding.ai_fallback_used is True

    manual = await service.create_finding(
        engagement_id="e1",
        title="Manual observation",
        description="Noted during fieldwork.",
        severity=FindingSeverity.LOW,
        created_by="u1",
    )
    assert manual.ai_model_alias is None
    assert manual.ai_cost_usd is None
    assert manual.ai_fallback_used is False
