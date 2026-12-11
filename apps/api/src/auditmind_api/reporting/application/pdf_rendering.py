"""Renders a report as a professional PDF — the same real evidence-cited content
``_render_report_markdown`` (services.py) produces, laid out with fpdf2 instead of Markdown.

fpdf2 (not a headless-browser/HTML-to-PDF pipeline) is a deliberate choice: this image is already
CPU-only and deliberately lean (see apps/api/Dockerfile's own comment on trimming the torch
install) — fpdf2 is pure Python with no system library dependencies (no Chromium, no
Pango/Cairo), so this feature adds zero build-time or image-size cost. The trade is imperative
layout code instead of CSS/Markdown, a fine trade for a document with this few, this well-known
section shapes.
"""

from __future__ import annotations

from datetime import datetime

from fpdf import FPDF

from auditmind_api.reporting.domain.entities import Finding, FindingEvidence, FindingSeverity

_SEVERITY_ORDER: dict[FindingSeverity, int] = {
    FindingSeverity.CRITICAL: 0,
    FindingSeverity.HIGH: 1,
    FindingSeverity.MEDIUM: 2,
    FindingSeverity.LOW: 3,
}

# The same severity/ink tokens as globals.css, hand-mirrored here since a PDF renderer can't read
# a CSS custom property — see that file's `--risk-*`/`--ink*` definitions for the source of truth.
_SEVERITY_COLOR: dict[FindingSeverity, tuple[int, int, int]] = {
    FindingSeverity.CRITICAL: (217, 48, 37),
    FindingSeverity.HIGH: (184, 134, 11),
    FindingSeverity.MEDIUM: (184, 134, 11),
    FindingSeverity.LOW: (26, 127, 55),
}
_INK = (13, 13, 13)
_INK_SECONDARY = (90, 90, 105)
_INK_MUTED = (130, 130, 145)
_LINE = (229, 229, 229)
_WARN_BG = (251, 243, 221)
_WARN_TEXT = (140, 100, 8)

# fpdf2's core (Helvetica/Times/Courier) fonts only render WinAnsi (cp1252) — every citation,
# description, or disposition reason is free-form user/AI text that may contain a real Unicode
# character (a curly quote, an em dash) those fonts can't draw. Substituting the closest ASCII
# equivalent is safer than letting a whole export fail on the one document a reviewer needs.
_UNSAFE_CHARS = {
    "—": "-",
    "–": "-",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "…": "...",
}


def _safe(text: str) -> str:
    for bad, good in _UNSAFE_CHARS.items():
        text = text.replace(bad, good)
    return text.encode("latin-1", "replace").decode("latin-1")


class _ReportPDF(FPDF):
    def footer(self) -> None:
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(*_INK_MUTED)
        self.cell(0, 10, f"Page {self.page_no()}/{{nb}}", align="C")


def _eval_lines(eval_summary: dict[str, object] | None, *, lookup_configured: bool) -> list[str]:
    """Plain-text mirror of ``_render_eval_section`` (services.py) — the same
    numbers and the same honesty lines, laid out for the PDF. The Markdown
    section is the source of truth; keep this in step with it."""
    if not lookup_configured:
        return [
            "AI evaluation data is not available in this deployment (the eval "
            "summary lookup is not configured), so no evaluation numbers can "
            "be presented in this report."
        ]
    if eval_summary is None:
        return [
            "No standing AI evaluation has been run for this engagement yet - "
            "run the standing evaluation (Evaluation panel) before relying on "
            "AI evaluation numbers for this engagement."
        ]
    aggregate = eval_summary.get("aggregate")
    aggregate = aggregate if isinstance(aggregate, dict) else {}
    created_at = eval_summary.get("created_at")
    lines = [
        "The standing AI evaluation - labelled transactions and Q&A with known "
        f"answers, seeded from the sample data - most recently run on "
        f"{created_at or 'an unknown date'} "
        f"(run `{str(eval_summary.get('run_id', ''))[:8]}...`, "
        f"{eval_summary.get('pass_count')} of {eval_summary.get('case_count')} "
        "Q&A cases passed). This section reflects the latest run at export "
        "time; the report's Markdown snapshot is the authoritative record."
    ]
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
                    line += " (definitional - the label is the rule's definition)"
                lines.append(line)
        if rule_metrics.get("benford_fired"):
            lines.append(
                "- Benford deviation: fired "
                f"(MAD {rule_metrics.get('benford_mad')}) - population-level "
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
    return lines


def _limitations_lines(
    eval_summary: dict[str, object] | None, *, lookup_configured: bool
) -> list[str]:
    """Plain-text mirror of ``_render_limitations_section`` (services.py) —
    the same mandatory limitations, laid out for the PDF."""
    lines = [
        "This report contains only findings a human confirmed - each one "
        "carries the reviewer and review time in its disposition history "
        "above. Findings that were rejected are excluded, and generation is "
        "blocked while any finding is still unsigned (draft), so nothing in "
        "this report is an unreviewed draft.",
        "No new testing was performed at generation time: this report is a "
        "snapshot of the findings confirmed up to generation, plus the "
        "latest standing AI evaluation (see the AI evaluation section for "
        "its run date).",
    ]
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
            f"on {transaction_count} labelled transactions - a sample, not "
            "the full population of this engagement's transactions. A rule "
            "that is precise on the sample may behave differently on "
            "unlabelled production data."
        )
    else:
        lines.append(
            "Rule precision/recall in the AI evaluation section were measured "
            "on the labelled sample data used by the standing evaluation - a "
            "sample, not the full population of this engagement's "
            "transactions. A rule that is precise on the sample may behave "
            "differently on unlabelled production data."
        )
    benford_size = f" (n={benford_sample_size})" if isinstance(benford_sample_size, int) else ""
    lines.append(
        "Benford's-law deviation is a population-level observation, "
        f"unreliable under ~1,000 records{benford_size} - it is reported as "
        "an observation, never scored as precision/recall."
    )
    lines.append(
        "ML ensemble flags are correlational signals ranked by feature "
        "contribution, not proof of fraud; every flag still needs the "
        "auditor's judgment, and a flag's explanation is only as good as "
        "the vendor history it was computed from."
    )
    lines.append(
        "Graph-test exceptions depend on vendor attributes (bank account, "
        "creator, approver, creation date) present in the transaction "
        "records; a vendor without those fields cannot be tested, and a "
        "graph test returning no data is not a clearance."
    )
    return lines


def _section(pdf: _ReportPDF, title: str, lines: list[str]) -> None:
    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(*_INK)
    pdf.cell(0, 8, _safe(title), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10.5)
    pdf.set_text_color(*_INK_SECONDARY)
    for line in lines:
        pdf.multi_cell(0, 5.5, _safe(line))
        pdf.ln(1.5)
    pdf.ln(3)


def render_report_pdf(
    *,
    version: int,
    generated_by: str,
    generated_at: datetime,
    findings: list[Finding],
    evidence_by_finding: dict[str, list[FindingEvidence]],
    eval_summary: dict[str, object] | None = None,
    eval_lookup_configured: bool = True,
) -> bytes:
    """Mirrors ``_render_report_markdown``'s content exactly — same sort order, same "none
    attached" honesty for a finding with no citations, same evidence-per-citation shape, same
    disposition history, same AI-evaluation section and same mandatory limitations section — laid
    out as a PDF instead of Markdown. Both functions read the same ``findings``/
    ``evidence_by_finding`` inputs ``generate_report()`` already assembles, so there is exactly one
    place a report's actual content comes from regardless of which format a reader asks for.
    The AI-evaluation numbers are the latest run at export time (see
    ``get_or_export_report_pdf``); the Markdown snapshot is authoritative.
    """
    pdf = _ReportPDF(format="letter")
    pdf.alias_nb_pages()
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.set_margins(20, 18, 20)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(*_INK)
    pdf.cell(0, 10, "Audit Report", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(*_INK_SECONDARY)
    pdf.cell(0, 6, _safe(f"Version {version}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, _safe(f"Generated by {generated_by}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(
        0,
        6,
        _safe(f"Generated at {generated_at.strftime('%Y-%m-%d %H:%M UTC')}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    pdf.ln(2)
    pdf.set_draw_color(*_LINE)
    pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
    pdf.ln(6)

    ordered = sorted(findings, key=lambda f: (_SEVERITY_ORDER[f.severity], f.title))

    if not ordered:
        pdf.set_font("Helvetica", "", 11)
        pdf.set_text_color(*_INK_SECONDARY)
        pdf.multi_cell(
            0,
            6,
            "No findings had been confirmed for this engagement at the time this report was "
            "generated.",
        )
        pdf.ln(4)
        _section(
            pdf,
            "AI evaluation",
            _eval_lines(eval_summary, lookup_configured=eval_lookup_configured),
        )
        _section(
            pdf,
            "Limitations",
            _limitations_lines(eval_summary, lookup_configured=eval_lookup_configured),
        )
        return bytes(pdf.output())

    counts: dict[FindingSeverity, int] = {s: 0 for s in FindingSeverity}
    for f in ordered:
        counts[f.severity] += 1
    summary = ", ".join(f"{counts[s]} {s.value}" for s in _SEVERITY_ORDER if counts[s] > 0)

    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(*_INK)
    pdf.cell(0, 8, "Executive Summary", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    pdf.set_text_color(*_INK_SECONDARY)
    pdf.multi_cell(0, 6, _safe(f"{len(ordered)} confirmed finding(s) - {summary}."))
    pdf.ln(4)

    for finding in ordered:
        color = _SEVERITY_COLOR[finding.severity]

        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(*color)
        pdf.cell(0, 5, _safe(finding.severity.value.upper()), new_x="LMARGIN", new_y="NEXT")

        pdf.set_font("Helvetica", "B", 13)
        pdf.set_text_color(*_INK)
        pdf.multi_cell(0, 7, _safe(finding.title))

        meta = f"Status: {finding.status.value}"
        if finding.control_id:
            meta += f"  |  Control: {finding.control_id}"
        pdf.set_font("Helvetica", "I", 9)
        pdf.set_text_color(*_INK_MUTED)
        pdf.cell(0, 5, _safe(meta), new_x="LMARGIN", new_y="NEXT")
        if finding.reviewed_by and finding.reviewed_at is not None:
            disposition = (
                f"Confirmed by {finding.reviewed_by} on "
                f"{finding.reviewed_at.strftime('%Y-%m-%d %H:%M UTC')}"
            )
        else:
            disposition = "Confirmed (reviewer not recorded)"
        if finding.disposition_reason:
            disposition += f" - {finding.disposition_reason}"
        pdf.cell(0, 5, _safe(f"Disposition: {disposition}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)

        pdf.set_font("Helvetica", "", 10.5)
        pdf.set_text_color(*_INK_SECONDARY)
        pdf.multi_cell(0, 5.5, _safe(finding.description))
        pdf.ln(1.5)

        evidence = evidence_by_finding.get(finding.id, [])
        if evidence:
            pdf.set_font("Helvetica", "B", 9)
            pdf.set_text_color(*_INK_MUTED)
            word = "citation" if len(evidence) == 1 else "citations"
            pdf.cell(
                0, 5, _safe(f"EVIDENCE ({len(evidence)} {word})"), new_x="LMARGIN", new_y="NEXT"
            )
            for item in evidence:
                y_before = pdf.get_y()
                pdf.set_x(pdf.l_margin + 4)
                pdf.set_font("Helvetica", "I", 9.5)
                pdf.set_text_color(*_INK_SECONDARY)
                pdf.multi_cell(pdf.epw - 4, 5, _safe(item.citation_text))
                pdf.set_x(pdf.l_margin + 4)
                pdf.set_font("Helvetica", "", 8)
                pdf.set_text_color(*_INK_MUTED)
                pdf.cell(
                    0,
                    4.5,
                    _safe(f"- source chunk {item.chunk_id[:8]}"),
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
                # Wave A — image evidence: the image document behind the
                # citation and the cited span's page + box, so the image
                # shows in the PDF evidence bundle (as a reference to the
                # document viewer, which holds the image itself).
                if item.document_id is not None:
                    pdf.set_x(pdf.l_margin + 4)
                    if item.bbox is not None:
                        image_line = (
                            f"- source image document {item.document_id[:8]}, page "
                            f"{int(item.bbox['page_number'])}, bbox "
                            f"({float(item.bbox['x0']):.2f}, "
                            f"{float(item.bbox['y0']):.2f})-"
                            f"({float(item.bbox['x1']):.2f}, "
                            f"{float(item.bbox['y1']):.2f}) - view the image "
                            "in the document viewer."
                        )
                    else:
                        image_line = (
                            f"- source image document {item.document_id[:8]} - "
                            "view the image in the document viewer."
                        )
                    pdf.cell(0, 4.5, _safe(image_line), new_x="LMARGIN", new_y="NEXT")
                # A thin left rule beside the quote — the same "evidence reads as a distinct
                # citation, not prose" treatment the in-app report view uses.
                pdf.set_draw_color(*_LINE)
                pdf.line(pdf.l_margin, y_before, pdf.l_margin, pdf.get_y())
                pdf.ln(2)
        else:
            pdf.set_fill_color(*_WARN_BG)
            pdf.set_text_color(*_WARN_TEXT)
            pdf.set_font("Helvetica", "", 9.5)
            pdf.multi_cell(
                0,
                6,
                "No evidence attached - this finding is not yet supported by cited source "
                "evidence.",
                fill=True,
            )
        pdf.ln(5)

    _section(
        pdf,
        "AI evaluation",
        _eval_lines(eval_summary, lookup_configured=eval_lookup_configured),
    )
    _section(
        pdf,
        "Limitations",
        _limitations_lines(eval_summary, lookup_configured=eval_lookup_configured),
    )

    return bytes(pdf.output())
