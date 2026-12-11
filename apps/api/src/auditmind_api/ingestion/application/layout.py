"""Layout-aware routing, snippet location, and vision comparison — Wave 7.

Pure functions, no I/O: the deterministic half of the multimodal parsing
upgrade, in the same style as ``extraction.py``. Everything here is
re-performable by hand from the parsed document, which is the point: a
reviewer can see exactly why a value was routed, where it came from, and
where two readings disagree.

Routing extension (extends the existing 0.95 / 0.80 cutoffs, never replaces
them):

* Handwriting and chart-estimated values are **always routed to human
  review regardless of score**: a value that would auto-post on confidence
  alone is floored to ``review`` when it is handwriting or a chart
  estimate. A value already at ``review`` or ``reject`` stays there — both
  are human-handled — with the reason recorded. Nothing handwriting or
  chart-estimated ever auto-posts.
* A chart-estimated value is an estimate, never a fact: it is flagged
  ``is_chart_estimate`` everywhere it travels, and must be shown labelled
  as an estimate, never cited as fact.
"""

from __future__ import annotations

import difflib
import uuid
from datetime import UTC, datetime
from typing import Any

from auditmind_api.ingestion.application.extraction import (
    AUTO_POST_THRESHOLD,
    REVIEW_THRESHOLD,
    InvoiceExtraction,
    route_confidence,
)
from auditmind_api.ingestion.domain.entities import ExtractionRouting
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    HandwritingStatus,
    LayoutPage,
    ParsedDocument,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
    SourceSnippet,
    VisionDisagreement,
    VisionReading,
)

#: A source snippet longer than this is truncated in storage — the snippet
#: is evidence, not a second copy of the document. The full value stays on
#: the extraction record itself.
_SNIPPET_MAX_CHARS = 500


def route_layout_value(
    confidence: float,
    *,
    is_handwriting: bool = False,
    is_chart_estimate: bool = False,
) -> tuple[ExtractionRouting, tuple[str, ...]]:
    """Routes one layout-aware value. Score-based routing first
    (``route_confidence``), then the Wave 7 floor: handwriting or a chart
    estimate can never auto-post, whatever the score says."""
    routing = route_confidence(confidence)
    reasons: list[str] = []
    if is_handwriting:
        reasons.append(
            "Value comes from handwriting: always routed to human review, "
            "regardless of confidence score."
        )
        if routing is ExtractionRouting.AUTO_POST:
            routing = ExtractionRouting.REVIEW
    if is_chart_estimate:
        reasons.append(
            "Value is estimated from chart axes: an estimate, never a fact — "
            "always routed to human review, regardless of confidence score."
        )
        if routing is ExtractionRouting.AUTO_POST:
            routing = ExtractionRouting.REVIEW
    if routing is ExtractionRouting.REVIEW and not reasons:
        reasons.append(
            f"Confidence {confidence:.2f} is below {AUTO_POST_THRESHOLD:.2f}; " "needs review."
        )
    elif routing is ExtractionRouting.REJECT:
        reasons.append(f"Confidence {confidence:.2f} is below {REVIEW_THRESHOLD:.2f}; rejected.")
    return routing, tuple(reasons)


def low_confidence_pages(parsed: ParsedDocument, *, threshold: float) -> tuple[LayoutPage, ...]:
    """Pages whose mean confidence is below the vision threshold — the
    pages the vision second reader is asked to re-read. A page with no
    blocks (empty page) is not low-confidence, it is empty: its mean
    confidence is 1.0 by construction, so it never triggers a re-read."""
    return tuple(page for page in parsed.pages if page.mean_confidence < threshold)


def compare_readings(
    first_text: str, second_text: str, *, page_number: int
) -> tuple[VisionDisagreement, ...]:
    """Line-level comparison of a first reading and a vision second
    reading. Lines that match are agreement; a replaced block is one
    disagreement per changed line pair (capped in length, verbatim
    values). Identical texts produce no disagreements. This is a
    deterministic text comparison — it says *where* the readings differ,
    never which one is right; adjudication is a human's job."""
    first_lines = [line.strip() for line in first_text.splitlines() if line.strip()]
    second_lines = [line.strip() for line in second_text.splitlines() if line.strip()]
    disagreements: list[VisionDisagreement] = []
    matcher = difflib.SequenceMatcher(a=first_lines, b=second_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        first_value = " | ".join(first_lines[i1:i2])[:_SNIPPET_MAX_CHARS]
        second_value = " | ".join(second_lines[j1:j2])[:_SNIPPET_MAX_CHARS]
        disagreements.append(
            VisionDisagreement(
                field_or_region=f"page {page_number}, lines {i1 + 1}–{i2}",
                first_value=first_value,
                second_value=second_value,
                note=(
                    "First reading vs vision second reading differ here. "
                    "The vision reading is a second reading, not ground truth — "
                    "a human decides which (if either) is correct."
                ),
            )
        )
    return tuple(disagreements)


def compare_field_values(
    first: dict[str, str], second: dict[str, str]
) -> tuple[VisionDisagreement, ...]:
    """Field-level comparison for structured second readings: every field
    present in either reading whose values differ is a disagreement;
    fields present in only one reading are disagreements too (a missing
    value is a difference, not an agreement)."""
    disagreements: list[VisionDisagreement] = []
    for name in sorted(set(first) | set(second)):
        first_value = first.get(name)
        second_value = second.get(name)
        if first_value == second_value:
            continue
        disagreements.append(
            VisionDisagreement(
                field_or_region=name,
                first_value=first_value if first_value is not None else "(not read)",
                second_value=(second_value if second_value is not None else "(not read)"),
                note=(
                    "First reading vs vision second reading differ here. "
                    "The vision reading is a second reading, not ground truth."
                ),
            )
        )
    return tuple(disagreements)


def locate_snippet(parsed: ParsedDocument, source_text: str) -> SourceSnippet | None:
    """Locates an extracted value's source span in the layout parse: the
    exact page region / text span it came from. Searches the reading-order
    text of each page for the span (falling back to its first line when the
    full span spans a line break), then takes the bounding box of the block
    containing the span's start — or the whole page when no block contains
    it, so the snippet says plainly that its location is approximate.
    Returns ``None`` when the span cannot be found on any page: a missing
    snippet is a gap, never a fabricated location."""
    candidates = [source_text]
    first_line = source_text.splitlines()[0].strip() if source_text.strip() else ""
    if first_line and first_line != source_text:
        candidates.append(first_line)
    for page in parsed.pages:
        for candidate in candidates:
            if not candidate.strip():
                continue
            offset = page.text.find(candidate)
            if offset < 0:
                continue
            block = next(
                (
                    b
                    for b in page.blocks
                    if b.char_start <= offset < b.char_end or b.char_start == offset
                ),
                None,
            )
            bbox = block.bbox if block is not None else BoundingBox.full_page(page.page_number)
            return SourceSnippet(
                page_number=page.page_number,
                bbox=bbox,
                text=candidate[:_SNIPPET_MAX_CHARS],
                block_kind=block.kind if block is not None else "text",
            )
    return None


def _normalise_amount_text(text: str) -> str:
    """Normalises a money string for comparison: "$2,321.70" and the
    Decimal "2321.70" are the same value, and a chart cell reading
    "$2,321.70" must match the extracted total "2321.70"."""
    return "".join(ch for ch in text if ch.isdigit() or ch in ".-")


def _flags_for_snippet(
    parsed: ParsedDocument, snippet: SourceSnippet, value_text: str
) -> tuple[bool, bool]:
    """Whether a located value is handwriting or a chart estimate: from the
    snippet's block kind, and — for chart estimates — from any
    chart-estimated table cell on the same page whose text matches the
    value (money-normalised). A value read off a chart keeps its estimate
    flag even when the block that located it is plain text."""
    is_handwriting = snippet.block_kind == "handwriting"
    is_chart_estimate = snippet.block_kind == "chart"
    if not is_chart_estimate:
        normalised_value = _normalise_amount_text(value_text)
        for page in parsed.pages:
            if page.page_number != snippet.page_number:
                continue
            for table in page.tables:
                for row in table.rows:
                    for cell in row:
                        if cell.is_chart_estimate and (
                            cell.text.strip() == value_text.strip()
                            or (
                                normalised_value
                                and _normalise_amount_text(cell.text) == normalised_value
                            )
                        ):
                            is_chart_estimate = True
    return is_handwriting, is_chart_estimate


def attach_field_sources(
    extraction: InvoiceExtraction, parsed: ParsedDocument
) -> dict[str, dict[str, Any]]:
    """Builds the per-field source record for one extraction: for every
    extracted field, its source snippet (page + bounding box + exact span),
    whether it is handwriting or a chart estimate, and its layout-aware
    routing. Fields whose span cannot be located get no snippet entry —
    the extraction endpoint shows them as unsourced, never with a
    fabricated location."""
    sources: dict[str, dict[str, Any]] = {}
    for name in (
        "vendor",
        "invoice_number",
        "invoice_date",
        "total",
        "subtotal",
        "tax",
    ):
        field = extraction.field(name)
        if field is None:
            continue
        # The source span is the matched text — except for the vendor,
        # whose "source" is the descriptive note "first line of document"
        # (a layout heuristic, not a matched span). For such fields, fall
        # back to locating the value itself.
        snippet = locate_snippet(parsed, field.source)
        if snippet is None and isinstance(field.value, str):
            snippet = locate_snippet(parsed, field.value)
        if snippet is None:
            sources[name] = {
                "page_number": None,
                "bbox": None,
                "text": None,
                "block_kind": None,
                "is_handwriting": False,
                "is_chart_estimate": False,
                "routing": route_confidence(field.confidence).value,
            }
            continue
        value_text = str(field.value)
        is_handwriting, is_chart_estimate = _flags_for_snippet(parsed, snippet, value_text)
        routing, _reasons = route_layout_value(
            field.confidence,
            is_handwriting=is_handwriting,
            is_chart_estimate=is_chart_estimate,
        )
        sources[name] = {
            "page_number": snippet.page_number,
            "bbox": snippet.bbox.to_dict(),
            "text": snippet.text,
            "block_kind": snippet.block_kind,
            "is_handwriting": is_handwriting,
            "is_chart_estimate": is_chart_estimate,
            "routing": routing.value,
        }
    return sources


def derive_review_items(
    *,
    document_id: str,
    engagement_id: str,
    parsed: ParsedDocument,
    extraction: InvoiceExtraction | None,
    readings: tuple[VisionReading, ...] = (),
) -> tuple[ParseReviewItem, ...]:
    """Derives the human review queue for one parsed document: every value
    that may not auto-post, with its reason and source snippet. Sources,
    in priority order: handwriting pages, chart-estimate cells, fields
    whose layout-aware routing is not auto-post, and vision disagreements.
    Items are de-duplicated on (kind, field, reason) — one page's
    handwriting is one queue item, not one per line."""
    items: list[ParseReviewItem] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(
        *,
        item_kind: str,
        field_name: str,
        reason: ReviewItemReason,
        confidence: float,
        snippet: SourceSnippet | None,
    ) -> None:
        key = (item_kind, field_name, reason.value)
        if key in seen:
            return
        seen.add(key)
        items.append(
            ParseReviewItem(
                id=str(uuid.uuid4()),
                document_id=document_id,
                engagement_id=engagement_id,
                item_kind=item_kind,
                field_name=field_name,
                reason=reason,
                confidence=confidence,
                snippet=snippet,
                status=ReviewItemStatus.PENDING,
                created_at=datetime.now(UTC),
            )
        )

    for page in parsed.pages:
        if page.handwriting in (
            HandwritingStatus.SUSPECTED,
            HandwritingStatus.CONFIRMED,
        ):
            _add(
                item_kind="page",
                field_name=f"page {page.page_number}",
                reason=ReviewItemReason.HANDWRITING,
                confidence=page.mean_confidence,
                snippet=SourceSnippet(
                    page_number=page.page_number,
                    bbox=BoundingBox.full_page(page.page_number),
                    text=page.text[:_SNIPPET_MAX_CHARS],
                    block_kind="handwriting",
                ),
            )
        for table in page.tables:
            for row in table.rows:
                for cell in row:
                    if cell.is_chart_estimate:
                        _add(
                            item_kind="cell",
                            field_name=(
                                f"page {page.page_number} table "
                                f"row {cell.row + 1} col {cell.col + 1}"
                            ),
                            reason=ReviewItemReason.CHART_ESTIMATE,
                            confidence=cell.confidence,
                            snippet=SourceSnippet(
                                page_number=page.page_number,
                                bbox=cell.bbox,
                                text=cell.text,
                                block_kind="chart",
                            ),
                        )
    if extraction is not None:
        sources = attach_field_sources(extraction, parsed)
        for name in (
            "vendor",
            "invoice_number",
            "invoice_date",
            "total",
            "subtotal",
            "tax",
        ):
            field = extraction.field(name)
            if field is None:
                continue
            source = sources.get(name, {})
            is_handwriting = bool(source.get("is_handwriting", False))
            is_chart_estimate = bool(source.get("is_chart_estimate", False))
            routing, _reasons = route_layout_value(
                field.confidence,
                is_handwriting=is_handwriting,
                is_chart_estimate=is_chart_estimate,
            )
            if routing is ExtractionRouting.AUTO_POST:
                continue
            reason = ReviewItemReason.LOW_CONFIDENCE
            if is_handwriting:
                reason = ReviewItemReason.HANDWRITING
            elif is_chart_estimate:
                reason = ReviewItemReason.CHART_ESTIMATE
            snippet_dict = source.get("bbox")
            snippet = None
            if snippet_dict is not None and source.get("text") is not None:
                snippet = SourceSnippet(
                    page_number=int(source["page_number"]),
                    bbox=BoundingBox.from_dict(snippet_dict),
                    text=str(source["text"]),
                    block_kind=str(source.get("block_kind") or "text"),
                )
            _add(
                item_kind="field",
                field_name=name,
                reason=reason,
                confidence=field.confidence,
                snippet=snippet,
            )
    for reading in readings:
        for disagreement in reading.disagreements:
            _add(
                item_kind="field",
                field_name=disagreement.field_or_region,
                reason=ReviewItemReason.VISION_DISAGREEMENT,
                confidence=0.0,
                snippet=None,
            )
    return tuple(items)
