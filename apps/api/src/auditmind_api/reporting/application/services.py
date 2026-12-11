"""Application service orchestrating findings, citations, and report generation.

No SQL, no HTTP, no framework import here — only coordination of the ports, the same pattern
``IdentityService`` and ``IngestionService`` already established.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from auditmind_api.reporting.application.exceptions import (
    ChunkEngagementMismatchError,
    ChunkNotFoundError,
    InvalidFindingTransitionError,
    MissingDispositionReasonError,
    UnsignedFindingsBlockReportError,
)
from auditmind_api.reporting.application.pdf_rendering import render_report_pdf
from auditmind_api.reporting.domain.entities import (
    Finding,
    FindingEvidence,
    FindingSeverity,
    FindingStatus,
    Report,
)
from auditmind_api.reporting.domain.ports import (
    AuditTrailRecorder,
    ChunkLookup,
    EvalSummaryLookup,
    FindingEvidenceRepository,
    FindingRepository,
    ReportFileStorage,
    ReportRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

_SEVERITY_ORDER: dict[FindingSeverity, int] = {
    FindingSeverity.CRITICAL: 0,
    FindingSeverity.HIGH: 1,
    FindingSeverity.MEDIUM: 2,
    FindingSeverity.LOW: 3,
}


def _render_eval_section(eval_summary: dict[str, object] | None, *, lookup_configured: bool) -> str:
    """The report's "AI evaluation" section: the latest standing-eval numbers
    with their date, or an honest statement that there are none yet.

    Every number comes from the stored run's aggregate, read defensively —
    a missing key omits that line, never invents a number. The round-dollar
    line is labelled definitional (its ground truth IS its definition), and
    Benford is reported as an observation, never scored as precision/recall
    — the same honesty rules the standing eval itself applies."""
    lines = ["## AI evaluation", ""]
    if not lookup_configured:
        lines.append(
            "AI evaluation data is not available in this deployment (the eval "
            "summary lookup is not configured), so no evaluation numbers can "
            "be presented in this report."
        )
        return "\n".join(lines)
    if eval_summary is None:
        lines.append(
            "No standing AI evaluation has been run for this engagement yet — "
            "run the standing evaluation (Evaluation panel) before relying on "
            "AI evaluation numbers for this engagement."
        )
        return "\n".join(lines)
    aggregate = eval_summary.get("aggregate")
    aggregate = aggregate if isinstance(aggregate, dict) else {}
    created_at = eval_summary.get("created_at")
    lines.append(
        "The standing AI evaluation — labelled transactions and Q&A with known "
        f"answers, seeded from the sample data — most recently run on "
        f"{created_at or 'an unknown date'} "
        f"(run `{str(eval_summary.get('run_id', ''))[:8]}…`, "
        f"{eval_summary.get('pass_count')} of {eval_summary.get('case_count')} "
        "Q&A cases passed)."
    )
    lines.append("")
    rule_metrics = aggregate.get("rule_metrics")
    if isinstance(rule_metrics, dict):
        rules = rule_metrics.get("rules")
        if isinstance(rules, list):
            for rule in rules:
                if not isinstance(rule, dict):
                    continue
                name = str(rule.get("rule", "")).replace("_", " ")
                precision = rule.get("precision")
                recall = rule.get("recall")
                if precision is None or recall is None:
                    continue
                line = f"- {name}: precision {float(precision):.2f}, recall {float(recall):.2f}"
                if rule.get("definitional"):
                    line += " (definitional — the label is the rule's definition)"
                lines.append(line)
        if rule_metrics.get("benford_fired"):
            lines.append(
                "- Benford deviation: fired "
                f"(MAD {rule_metrics.get('benford_mad')}) — population-level "
                "observation, not scored as precision/recall."
            )
    by_query_type = aggregate.get("by_query_type")
    if isinstance(by_query_type, dict):
        for query_type, metrics in sorted(by_query_type.items()):
            if not isinstance(metrics, dict):
                continue
            recall = metrics.get("retrieval_recall")
            accuracy = metrics.get("mean_citation_accuracy")
            if recall is None:
                continue
            line = f"- Q&A retrieval recall ({query_type}): {float(recall):.2f}"
            if accuracy is not None:
                line += f", mean citation accuracy {float(accuracy):.2f}"
            lines.append(line)
    if aggregate.get("answer_available") is False:
        lines.append(
            "- No LLM answer could be generated for this run (no provider "
            "configured, halted, or guardrail-blocked), so the Q&A numbers "
            "above are retrieval-only."
        )
    return "\n".join(lines)


def _render_limitations_section(
    eval_summary: dict[str, object] | None, *, lookup_configured: bool
) -> str:
    """The report's mandatory limitations section: what was NOT tested,
    sample vs population, and known model limits. Every claim here is either
    structural (true by how generation works) or read defensively out of the
    same eval summary the AI-evaluation section uses — a missing key omits
    that line, never invents a number."""
    lines = ["## Limitations", ""]
    lines.append(
        "This report contains only findings a human confirmed — each one "
        "carries the reviewer and review time in its disposition history "
        "below. Findings that were rejected are excluded, and generation is "
        "blocked while any finding is still unsigned (draft), so nothing in "
        "this report is an unreviewed draft."
    )
    lines.append("")
    lines.append(
        "No new testing was performed at generation time: this report is a "
        "snapshot of the findings confirmed up to generation, plus the "
        "latest standing AI evaluation (see the AI evaluation section for "
        "its run date)."
    )
    lines.append("")
    transaction_count: object = None
    benford_sample_size: object = None
    if lookup_configured and eval_summary is not None:
        aggregate = eval_summary.get("aggregate")
        if isinstance(aggregate, dict):
            rule_metrics = aggregate.get("rule_metrics")
            if isinstance(rule_metrics, dict):
                transaction_count = rule_metrics.get("transaction_count")
                benford_sample_size = rule_metrics.get("benford_sample_size")
    if isinstance(transaction_count, int):
        lines.append(
            f"Rule precision/recall in the AI evaluation section were measured "
            f"on {transaction_count} labelled transactions — a sample, not "
            "the full population of this engagement's transactions. A rule "
            "that is precise on the sample may behave differently on "
            "unlabelled production data."
        )
    else:
        lines.append(
            "Rule precision/recall in the AI evaluation section were measured "
            "on the labelled sample data used by the standing evaluation — a "
            "sample, not the full population of this engagement's "
            "transactions. A rule that is precise on the sample may behave "
            "differently on unlabelled production data."
        )
    lines.append("")
    benford_size = f" (n={benford_sample_size})" if isinstance(benford_sample_size, int) else ""
    lines.append(
        "Benford's-law deviation is a population-level observation, "
        f"unreliable under ~1,000 records{benford_size} — it is reported as "
        "an observation, never scored as precision/recall."
    )
    lines.append("")
    lines.append(
        "ML ensemble flags are correlational signals ranked by feature "
        "contribution, not proof of fraud; every flag still needs the "
        "auditor's judgment, and a flag's explanation is only as good as "
        "the vendor history it was computed from."
    )
    lines.append("")
    lines.append(
        "Graph-test exceptions depend on vendor attributes (bank account, "
        "creator, approver, creation date) present in the transaction "
        "records; a vendor without those fields cannot be tested, and a "
        "graph test returning no data is not a clearance."
    )
    return "\n".join(lines)


def _render_report_markdown(
    *,
    engagement_id: str,
    version: int,
    findings: list[Finding],
    evidence_by_finding: dict[str, list[FindingEvidence]],
    eval_summary: dict[str, object] | None = None,
    eval_lookup_configured: bool = True,
) -> str:
    """Renders a confirmed-findings snapshot as evidence-cited Markdown — every claim in the
    document traces back to either a cited passage (a real ``FindingEvidence`` row) or is
    explicitly labelled as having none, never presented as fact without one (the "citation-only
    answers" principle this enforces)."""
    ordered = sorted(findings, key=lambda f: (_SEVERITY_ORDER[f.severity], f.title))

    lines = [f"# Audit Report — Engagement {engagement_id} (v{version})", ""]

    if not ordered:
        lines.append(
            "No findings had been confirmed for this engagement at the time this report was "
            "generated."
        )
        lines.append("")
        lines.append(_render_eval_section(eval_summary, lookup_configured=eval_lookup_configured))
        lines.append("")
        lines.append(
            _render_limitations_section(eval_summary, lookup_configured=eval_lookup_configured)
        )
        return "\n".join(lines).rstrip() + "\n"

    counts: dict[FindingSeverity, int] = {severity: 0 for severity in FindingSeverity}
    for finding in ordered:
        counts[finding.severity] += 1
    summary = ", ".join(
        f"{counts[severity]} {severity.value}"
        for severity in _SEVERITY_ORDER
        if counts[severity] > 0
    )
    lines.append(f"**Executive summary:** {len(ordered)} confirmed finding(s) — {summary}.")
    lines.append("")

    for finding in ordered:
        lines.append(f"## [{finding.severity.value.upper()}] {finding.title}")
        lines.append("")
        control_note = f" · Control: {finding.control_id}" if finding.control_id else ""
        lines.append(f"*Status: {finding.status.value}{control_note}*")
        lines.append("")
        # Disposition history — the evidence bundle for a finding is not
        # complete without who signed it off and when. A confirmed finding
        # always has a reviewer; the fallback covers rows written before
        # this rendering existed, which must not render as a fabricated name.
        if finding.reviewed_by and finding.reviewed_at is not None:
            disposition = (
                f"Confirmed by {finding.reviewed_by} on "
                f"{finding.reviewed_at.strftime('%Y-%m-%d %H:%M UTC')}"
            )
        else:
            disposition = "Confirmed (reviewer not recorded)"
        if finding.disposition_reason:
            disposition += f" — {finding.disposition_reason}"
        lines.append(f"*Disposition: {disposition}*")
        lines.append("")
        lines.append(finding.description)
        lines.append("")

        evidence = evidence_by_finding.get(finding.id, [])
        if evidence:
            citation_word = "citation" if len(evidence) == 1 else "citations"
            lines.append(f"**Evidence ({len(evidence)} {citation_word}):**")
            lines.append("")
            for item in evidence:
                quoted = item.citation_text.replace("\n", "\n> ")
                lines.append(f"> {quoted}")
                lines.append(">")
                lines.append(f"> — source chunk `{item.chunk_id[:8]}…`")
                image_line = _render_evidence_image_line(item)
                if image_line is not None:
                    lines.append(image_line)
                lines.append("")
        else:
            lines.append("**Evidence:** none attached.")
            lines.append("")

    lines.append("")
    lines.append(_render_eval_section(eval_summary, lookup_configured=eval_lookup_configured))
    lines.append("")
    lines.append(
        _render_limitations_section(eval_summary, lookup_configured=eval_lookup_configured)
    )

    return "\n".join(lines).rstrip() + "\n"


def _validate_evidence_bbox(bbox: dict[str, float]) -> None:
    """A Wave A image-evidence bounding box must be a valid normalised
    rectangle on a real page: ``page_number`` >= 1, every coordinate in
    [0, 1], and ``x1 > x0`` / ``y1 > y0``. Anything else is refused
    rather than persisted as a box that points at nothing."""
    try:
        page_number = int(bbox["page_number"])
        x0 = float(bbox["x0"])
        y0 = float(bbox["y0"])
        x1 = float(bbox["x1"])
        y1 = float(bbox["y1"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError("bbox must have page_number, x0, y0, x1 and y1.") from exc
    if page_number < 1:
        raise ValidationError("bbox page_number must be >= 1.")
    for name, value in (("x0", x0), ("y0", y0), ("x1", x1), ("y1", y1)):
        if not 0.0 <= value <= 1.0:
            raise ValidationError(f"bbox {name}={value} is outside [0, 1].")
    if x1 <= x0 or y1 <= y0:
        raise ValidationError("bbox is inverted or empty.")


def _render_evidence_image_line(item: FindingEvidence) -> str | None:
    """The image-evidence line for one citation in a Markdown report:
    the image document behind it and the cited span's page + box — so
    the image shows in the evidence bundle, not just the quoted text.
    ``None`` for text-only evidence. The image itself is viewed in the
    document viewer (preview endpoint); a Markdown snapshot cannot carry
    the binary, and this line says where to find it instead of
    pretending otherwise."""
    if item.document_id is None:
        return None
    if item.bbox is not None:
        return (
            f"> — source image document `{item.document_id[:8]}…`, page "
            f"{int(item.bbox['page_number'])}, bbox "
            f"({float(item.bbox['x0']):.2f}, {float(item.bbox['y0']):.2f})–"
            f"({float(item.bbox['x1']):.2f}, {float(item.bbox['y1']):.2f}) "
            "— view the image in the document viewer."
        )
    return (
        f"> — source image document `{item.document_id[:8]}…` "
        "— view the image in the document viewer."
    )


class ReportingService:
    def __init__(
        self,
        finding_repository: FindingRepository,
        evidence_repository: FindingEvidenceRepository,
        report_repository: ReportRepository,
        chunk_lookup: ChunkLookup,
        audit_recorder: AuditTrailRecorder,
        report_file_storage: ReportFileStorage,
        eval_summary_lookup: EvalSummaryLookup | None = None,
    ) -> None:
        self._findings = finding_repository
        self._evidence = evidence_repository
        self._reports = report_repository
        self._chunks = chunk_lookup
        self._audit = audit_recorder
        self._report_files = report_file_storage
        # Optional: when set, every generated report carries the latest
        # standing-eval numbers with their date; with None the report says
        # honestly that evaluation data is not available in this deployment.
        self._eval_summary = eval_summary_lookup

    async def create_finding(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: FindingSeverity,
        created_by: str,
        control_id: str | None = None,
        ai_model_alias: str | None = None,
        ai_cost_usd: float | None = None,
        ai_fallback_used: bool = False,
    ) -> Finding:
        """Records a new finding, always ``draft`` — nothing is audit-ready until a human
        confirms it.

        A blank title or description is rejected here, in the service, not only by the
        HTTP schema (``Field(min_length=1)`` lets a whitespace-only string through,
        and the investigation agent drafts findings through this service with no schema
        at all): a blank finding would otherwise flow into a report as an empty heading.
        """
        if not title.strip():
            raise ValidationError("A finding requires a non-empty title.")
        if not description.strip():
            raise ValidationError("A finding requires a non-empty description.")
        finding = Finding(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            title=title,
            description=description,
            severity=severity,
            status=FindingStatus.DRAFT,
            control_id=control_id,
            created_by=created_by,
            created_at=datetime.now(UTC),
            ai_model_alias=ai_model_alias,
            ai_cost_usd=ai_cost_usd,
            ai_fallback_used=ai_fallback_used,
        )
        return await self._findings.create(finding)

    async def attach_evidence(
        self,
        *,
        finding_id: str,
        chunk_id: str,
        citation_text: str,
        document_id: str | None = None,
        bbox: dict[str, float] | None = None,
    ) -> FindingEvidence:
        """Attaches one citation to a finding — the concrete building block of the citation graph.

        Verifies the cited chunk actually belongs to the finding's own engagement before insert —
        see ``ChunkLookup``'s docstring for why this is needed even though Row-Level Security
        already governs the read: a user who is a member of two engagements could otherwise cite a
        chunk from one engagement on a finding that belongs to the other.

        A whitespace-only citation is rejected for the same reason as a blank finding title
        (see ``create_finding``): it would render in a report as an empty quotation.

        Wave A — image evidence: ``document_id`` + ``bbox`` name the image
        document behind the citation (e.g. a photographed invoice) and the
        cited span's box on its page (``{"page_number", "x0", "y0", "x1",
        "y1"}``, normalised 0..1). The document must be the document the
        cited chunk actually came from — a mismatch is refused — and the
        box must be a valid normalised rectangle. Both are optional:
        text-only evidence carries neither.
        """
        if not citation_text.strip():
            raise ValidationError("Evidence requires a non-empty citation text.")
        if bbox is not None:
            _validate_evidence_bbox(bbox)
        finding = await self._findings.get(finding_id)
        if finding is None:
            raise NotFoundError(f"Finding {finding_id} not found.")

        chunk_engagement_id = await self._chunks.get_engagement_id(chunk_id)
        if chunk_engagement_id is None:
            raise ChunkNotFoundError(f"Chunk {chunk_id} not found.")
        if chunk_engagement_id != finding.engagement_id:
            raise ChunkEngagementMismatchError(
                f"Chunk {chunk_id} belongs to a different engagement than finding {finding_id}."
            )
        if document_id is not None:
            chunk_document = await self._chunks.get_chunk_document(chunk_id)
            if chunk_document is None:
                raise ChunkNotFoundError(f"Chunk {chunk_id} not found.")
            if chunk_document[1] != document_id:
                raise ValidationError(
                    "document_id does not match the document the cited chunk came from."
                )

        evidence = FindingEvidence(
            id=str(uuid.uuid4()),
            finding_id=finding_id,
            engagement_id=finding.engagement_id,
            chunk_id=chunk_id,
            citation_text=citation_text,
            created_at=datetime.now(UTC),
            document_id=document_id,
            bbox=dict(bbox) if bbox is not None else None,
        )
        return await self._evidence.create(evidence)

    async def confirm_finding(self, *, finding_id: str, reviewed_by: str) -> Finding:
        return await self._disposition_finding(
            finding_id=finding_id,
            reviewed_by=reviewed_by,
            new_status=FindingStatus.CONFIRMED,
            disposition_reason=None,
        )

    async def reject_finding(
        self, *, finding_id: str, reviewed_by: str, disposition_reason: str
    ) -> Finding:
        if not disposition_reason.strip():
            raise MissingDispositionReasonError(
                "Rejecting a finding requires a non-empty disposition reason."
            )
        return await self._disposition_finding(
            finding_id=finding_id,
            reviewed_by=reviewed_by,
            new_status=FindingStatus.REJECTED,
            disposition_reason=disposition_reason,
        )

    async def _disposition_finding(
        self,
        *,
        finding_id: str,
        reviewed_by: str,
        new_status: FindingStatus,
        disposition_reason: str | None,
    ) -> Finding:
        finding = await self._findings.get(finding_id)
        if finding is None:
            raise NotFoundError(f"Finding {finding_id} not found.")
        if finding.status != FindingStatus.DRAFT:
            raise InvalidFindingTransitionError(
                f"Finding {finding_id} is already {finding.status.value}, not awaiting disposition."
            )
        if finding.created_by == reviewed_by:
            raise ValidationError(
                "A finding's author cannot confirm or reject it — "
                "a second person must review it (four-eyes, same rule as report approval)."
            )

        reviewed_at = datetime.now(UTC)
        await self._findings.update_disposition(
            finding_id=finding_id,
            status=new_status,
            reviewed_by=reviewed_by,
            reviewed_at=reviewed_at,
            disposition_reason=disposition_reason,
        )
        updated = await self._findings.get(finding_id)
        assert updated is not None  # just written above, in the same transaction

        await self._audit.record(
            engagement_id=finding.engagement_id,
            actor_id=reviewed_by,
            action=f"finding.{new_status.value}",
            subject_type="finding",
            subject_id=finding_id,
            before_state={"status": finding.status.value},
            after_state={"status": new_status.value, "disposition_reason": disposition_reason},
        )
        return updated

    async def list_findings(self, engagement_id: str) -> list[Finding]:
        return await self._findings.list_for_engagement(engagement_id)

    async def get_finding(self, finding_id: str) -> Finding:
        finding = await self._findings.get(finding_id)
        if finding is None:
            raise NotFoundError(f"Finding {finding_id} not found.")
        return finding

    async def list_finding_evidence(self, finding_id: str) -> list[FindingEvidence]:
        return await self._evidence.list_for_finding(finding_id)

    async def generate_report(self, *, engagement_id: str, generated_by: str) -> Report:
        """Compiles every currently ``confirmed`` finding for an engagement into a new, versioned
        report snapshot, rendered as an evidence-cited Markdown document.

        BLOCKED — not warned, not silently filtered — while any finding for the engagement is
        still ``draft`` (unsigned): a report must never go out while an unreviewed finding sits
        beside the confirmed ones, and silently dropping the draft would hide exactly the item
        the auditor still owes a decision on. The 409 names every unsigned finding so the caller
        can disposition them and retry. A ``rejected`` finding does not block: it was
        dispositioned (signed off as rejected) and is excluded from the report by that decision.

        Deliberately reads from ``list_confirmed_for_engagement`` rather than accepting a
        caller-supplied list of finding ids — "no report content sourced from an unconfirmed AI
        draft" is enforced structurally, not by trusting every call site to filter correctly.

        The rendered ``body_markdown`` is snapshotted once, here, alongside ``finding_ids`` — not
        recomputed on every read — so a report's content can never drift if evidence is attached
        to one of its findings after the fact.
        """
        unsigned = [
            finding
            for finding in await self._findings.list_for_engagement(engagement_id)
            if finding.status == FindingStatus.DRAFT
        ]
        if unsigned:
            unsigned_list = [
                {
                    "id": finding.id,
                    "title": finding.title,
                    "severity": finding.severity.value,
                    "status": finding.status.value,
                }
                for finding in unsigned
            ]
            listed = "; ".join(
                f"{finding.title} ({finding.severity.value}, id {finding.id})"
                for finding in unsigned
            )
            raise UnsignedFindingsBlockReportError(
                "Report generation is blocked: "
                f"{len(unsigned)} finding(s) are still unsigned (draft) and must be "
                f"confirmed or rejected first: {listed}.",
                unsigned_findings=unsigned_list,
            )
        confirmed = await self._findings.list_confirmed_for_engagement(engagement_id)
        version = await self._reports.next_version_for_engagement(engagement_id)
        evidence_by_finding = {
            finding.id: await self._evidence.list_for_finding(finding.id) for finding in confirmed
        }
        # The latest standing-eval numbers with their date — every report
        # carries them (or an honest statement that none exist yet), so a
        # report never silently predates the evaluation it was generated
        # under. A lookup failure here must not fail report generation: the
        # section degrades to "not available" rather than losing the report.
        eval_summary: dict[str, object] | None = None
        eval_lookup_configured = self._eval_summary is not None
        if self._eval_summary is not None:
            try:
                eval_summary = await self._eval_summary.get_latest_eval_summary(engagement_id)
            except Exception:
                eval_lookup_configured = False
        report = Report(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            version=version,
            generated_by=generated_by,
            generated_at=datetime.now(UTC),
            finding_ids=tuple(f.id for f in confirmed),
            body_markdown=_render_report_markdown(
                engagement_id=engagement_id,
                version=version,
                findings=confirmed,
                evidence_by_finding=evidence_by_finding,
                eval_summary=eval_summary,
                eval_lookup_configured=eval_lookup_configured,
            ),
        )
        created = await self._reports.create(report)
        # The generation itself is an auditable act — the artifact a later
        # reviewer signs off on — so it joins the trail alongside the
        # finding dispositions and the report's own approval/rejection.
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=generated_by,
            action="reporting.report_generated",
            subject_type="report",
            subject_id=created.id,
            before_state=None,
            after_state={
                "version": created.version,
                "finding_count": len(confirmed),
                "finding_ids": [finding.id for finding in confirmed],
            },
        )
        return created

    async def list_reports(self, engagement_id: str) -> list[Report]:
        return await self._reports.list_for_engagement(engagement_id)

    async def get_report(self, report_id: str) -> Report:
        report = await self._reports.get(report_id)
        if report is None:
            raise NotFoundError(f"Report {report_id} not found.")
        return report

    async def review_report(
        self, *, report_id: str, engagement_id: str, reviewed_by: str, approve: bool
    ) -> Report:
        """Approves or rejects a generated report. Two governance rules, both
        enforced here rather than trusted to the caller: only a ``draft`` can
        be decided (a decision is terminal — correcting it means generating a
        new report version, not rewriting the record of what was decided),
        and the reviewer cannot be the report's author (four-eyes: the person
        who compiled the report cannot also sign it off)."""
        report = await self.get_report(report_id)
        if report.engagement_id != engagement_id:
            raise NotFoundError(f"Report {report_id} not found.")
        if report.status != "draft":
            raise ValidationError(
                f"Report v{report.version} is already {report.status}; " "a decision is terminal."
            )
        if report.generated_by == reviewed_by:
            raise ValidationError(
                "The report's author cannot approve or reject it — "
                "a second person must review it."
            )
        status = "approved" if approve else "rejected"
        updated = await self._reports.set_review(
            report_id=report_id, status=status, reviewed_by=reviewed_by
        )
        assert updated is not None
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=reviewed_by,
            action=f"reporting.report_{status}",
            subject_type="report",
            subject_id=report.id,
            before_state={"status": "draft"},
            after_state={"status": status},
        )
        return updated

    async def get_or_export_report_pdf(self, report_id: str) -> bytes:
        """Lazily generates a report's PDF on first request, then serves the same stored bytes on
        every later request — one round trip for the caller instead of a separate "export" action
        followed by a separate "download" action, at the cost of the first request being slower
        than the rest (real generation work, not a cache miss masking a bug).

        Rendered from the same ``findings``/``evidence_by_finding`` a Markdown report reads from
        (re-fetched here, not re-parsed out of ``body_markdown``) — one source of truth for a
        report's actual content regardless of which format a reader asks for.
        """
        report = await self.get_report(report_id)
        if report.exported_uri is not None:
            return await self._report_files.get(report.exported_uri)

        all_findings = await self._findings.list_for_engagement(report.engagement_id)
        findings = [f for f in all_findings if f.id in report.finding_ids]
        evidence_by_finding = {
            finding.id: await self._evidence.list_for_finding(finding.id) for finding in findings
        }
        # The PDF's AI-evaluation section reflects the latest eval run at
        # export time, not the run current at generation — the Markdown
        # snapshot in ``body_markdown`` is the authoritative record; the PDF
        # labels its section accordingly. Same degrade-on-failure rule as
        # ``generate_report``: a lookup failure must not lose the export.
        eval_summary: dict[str, object] | None = None
        eval_lookup_configured = self._eval_summary is not None
        if self._eval_summary is not None:
            try:
                eval_summary = await self._eval_summary.get_latest_eval_summary(
                    report.engagement_id
                )
            except Exception:
                eval_lookup_configured = False
        pdf_bytes = render_report_pdf(
            version=report.version,
            generated_by=report.generated_by,
            generated_at=report.generated_at,
            findings=findings,
            evidence_by_finding=evidence_by_finding,
            eval_summary=eval_summary,
            eval_lookup_configured=eval_lookup_configured,
        )
        storage_uri = await self._report_files.put(
            engagement_id=report.engagement_id, report_id=report.id, content=pdf_bytes
        )
        await self._reports.set_exported_uri(report_id=report.id, exported_uri=storage_uri)
        return pdf_bytes
