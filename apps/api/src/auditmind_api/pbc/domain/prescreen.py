"""Deterministic prescreen heuristics — pure functions, no I/O, no LLM.

The heuristic is the prescreen that runs when no LLM gateway is configured
(no API keys exist in this environment, and Docker is not installed, so no
live LLM call can run here). It is deliberately conservative: it can say
``MATCH`` only when the filename, the readable text, and the expected fields
all line up; anything ambiguous is ``NEEDS_REVIEW`` or ``INCOMPLETE`` at
modest confidence, which routes it to the human review queue. The LLM leg
(Wave 1 ``audit-cheap``) replaces this classifier through the same port when
a gateway URL is configured — the service records which one ran.

Expected document types are matched by keyword sets, not by exact filename:
a client names files however they like. Page completeness is checked from
the extracted text (a "page 1 of 3" marker with only 1 page present is a
gap); field presence is a case-insensitive search of the text for the field
name or a value-shaped match, and every extracted field carries the exact
source line it came from, so the reviewer can verify it in one glance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from auditmind_api.pbc.domain.entities import (
    DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD,
    ExtractedField,
    PrescreenVerdict,
)

#: Document-type keywords (lowercase, searched in filename + text). A type
#: not listed here falls back to matching on its own words.
_DOCUMENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "bank_statement": ("bank statement", "statement of account", "account statement"),
    "trial_balance": ("trial balance",),
    "general_ledger": ("general ledger", "gl extract", "ledger"),
    "invoice": ("invoice", "tax invoice"),
    "payroll": ("payroll", "payslip", "pay slip", "pay run"),
    "tax_return": ("tax return", "income tax return"),
    "financial_statements": (
        "financial statements",
        "statement of financial position",
        "balance sheet",
        "profit and loss",
    ),
    "board_minutes": ("board minutes", "minutes of meeting"),
    "contract": ("contract", "agreement", "engagement letter"),
    "insurance": ("insurance", "certificate of currency"),
}

#: Field names the prescreen looks for, with the patterns that count as a
#: value beside them (a date, a dollar amount, an account/ABN-style number).
_FIELD_PATTERNS: dict[str, str] = {
    "period_end": r"\b(30 june|31 december|30 june 20\d\d|31 december 20\d\d)\b",
    "total_amount": r"\$[\d,]+\.\d{2}",
    "date": r"\b\d{1,2} [A-Z][a-z]+ 20\d\d\b",
    "account_number": r"\b\d{6,}\b",
    "abn": r"\b\d{2} \d{3} \d{3} \d{3}\b",
    "entity_name": r"\b[A-Z][A-Za-z &]{3,}\b",
}

_PAGE_MARKER = re.compile(r"page\s+(\d+)\s+of\s+(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class HeuristicPrescreen:
    verdict: PrescreenVerdict
    confidence: float
    extracted_fields: list[ExtractedField]
    gaps: list[str]
    reasoning: str


def _keywords_for(document_type_expected: str) -> tuple[str, ...]:
    key = document_type_expected.strip().lower().replace(" ", "_")
    if key in _DOCUMENT_KEYWORDS:
        return _DOCUMENT_KEYWORDS[key]
    words = [w for w in re.split(r"[\s_-]+", key) if w]
    return tuple(words)


def _source_line(text: str, needle: str) -> str:
    """The first line containing ``needle`` (case-insensitive), trimmed to a
    readable snippet — the evidence beside the extracted value."""
    lower = needle.lower()
    for line in text.splitlines():
        if lower in line.lower():
            return line.strip()[:200]
    return text.strip()[:200] if text.strip() else "(no readable text)"


def classify_heuristic(
    *,
    filename: str,
    text: str,
    page_count: int,
    document_type_expected: str,
    expected_fields: tuple[str, ...] = (),
) -> HeuristicPrescreen:
    """Classifies one upload from its extracted text (empty text = unreadable
    scan or binary the extractor could not read). Pure: no file access."""
    searchable = f"{filename}\n{text}".lower()
    keywords = _keywords_for(document_type_expected)
    type_mentioned = any(kw in searchable for kw in keywords)
    extracted: list[ExtractedField] = []
    gaps: list[str] = []

    if not text.strip():
        return HeuristicPrescreen(
            verdict=PrescreenVerdict.UNREADABLE,
            confidence=0.85,
            extracted_fields=[],
            gaps=[
                "The file produced no readable text — it may be a scan, "
                "a photo, or a corrupt file."
            ],
            reasoning="No text could be extracted from the upload, so its "
            "contents cannot be checked against the request.",
        )

    # Page completeness: "Page 1 of 3" with only one page present is a gap.
    markers = _PAGE_MARKER.findall(text)
    if markers:
        highest_seen = max(int(m[0]) for m in markers)
        declared_total = max(int(m[1]) for m in markers)
        if highest_seen < declared_total:
            gaps.append(
                f"Pages appear incomplete: page {highest_seen} of "
                f"{declared_total} is the last page present."
            )

    for field_name in expected_fields:
        pattern = _FIELD_PATTERNS.get(field_name.lower())
        if pattern is None:
            if field_name.lower() in searchable:
                extracted.append(
                    ExtractedField(
                        field=field_name,
                        value=field_name,
                        source_snippet=_source_line(text, field_name),
                        confidence=0.6,
                    )
                )
            else:
                gaps.append(f"Expected field {field_name!r} was not found.")
            continue
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            extracted.append(
                ExtractedField(
                    field=field_name,
                    value=match.group(0),
                    source_snippet=_source_line(text, match.group(0)),
                    confidence=0.8,
                )
            )
        else:
            gaps.append(f"Expected field {field_name!r} was not found.")

    if not type_mentioned:
        return HeuristicPrescreen(
            verdict=PrescreenVerdict.WRONG_DOCUMENT,
            confidence=0.75,
            extracted_fields=extracted,
            gaps=gaps
            + [
                f"The file does not appear to be a "
                f"{document_type_expected.replace('_', ' ')} — none of its "
                f"identifying words were found in the filename or text."
            ],
            reasoning="The expected document type was not found in the "
            "filename or the extracted text.",
        )
    if gaps:
        return HeuristicPrescreen(
            verdict=PrescreenVerdict.INCOMPLETE,
            confidence=0.65,
            extracted_fields=extracted,
            gaps=gaps,
            reasoning="The document looks like the right type, but expected "
            "content is missing (see gaps).",
        )
    confidence = 0.85 if extracted else 0.78
    if page_count <= 0:
        confidence = min(confidence, 0.72)
    return HeuristicPrescreen(
        verdict=PrescreenVerdict.MATCH,
        confidence=confidence,
        extracted_fields=extracted,
        gaps=[],
        reasoning="Filename and text match the expected document type and "
        "all expected fields were found with source snippets.",
    )


def needs_human_review(*, verdict: PrescreenVerdict, confidence: float) -> bool:
    """The queue rule, shared by the service and the domain tests: below the
    threshold, or anything but a confident match, a human reviews it."""
    if confidence < DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD:
        return True
    return verdict is not PrescreenVerdict.MATCH
