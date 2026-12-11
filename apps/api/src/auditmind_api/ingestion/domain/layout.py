"""Domain entities for Wave 7 — layout-aware multimodal parsing.

Plain, framework-free dataclasses — no SQLAlchemy, no FastAPI, no parsing
library. These are the shapes every parser backend (the shipped local
parser, Docling, LlamaParse, LandingAI, Textract, Document AI) must produce,
so the application layer never depends on a vendor's response format.

Coordinates are **normalised** (0..1 across the page, origin top-left) so a
citation survives a re-render at any resolution: a bounding box is a page +
``(x0, y0, x1, y1)`` rectangle, never a pixel count. Confidence is always in
[0, 1].

Honesty rules baked into the types (research report Q2e, Rankings #7):

* Handwriting has **no credible published audit-grade accuracy rate** — the
  types carry ``handwriting`` as a flag that forces human review, never a
  published accuracy figure, and the UI/docs must say a pilot on the
  client's own worst scans is required before promising accuracy.
* A chart value estimated from axes is an **estimate**, never a fact:
  ``LayoutCell.is_chart_estimate`` forces review and the value must be
  shown labelled as an estimate, never cited as fact.
* A vision-model reading is a **second reading**, never ground truth:
  ``VisionReading`` is labelled as such and disagreements with the first
  reading are recorded, never silently resolved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

#: The vision second-reader aliases from the Wave 1 router
#: (``services/agent-orchestrator/config/litellm.yaml``). The default is the
#: long-document / multimodal alias; the primary alias is the fallback
#: second reader. Production callers use the alias, never a vendor model id.
VISION_ALIAS_DEFAULT = "audit-long-doc"
VISION_ALIAS_FALLBACK = "audit-primary"

#: Below this per-page mean confidence a page is routed to the vision
#: second reader. Configurable per deployment
#: (``AUDITMIND_MULTIMODAL_VISION_THRESHOLD``); the default matches the
#: existing review threshold so "needs review" and "needs a second reader"
#: agree with each other.
VISION_THRESHOLD_DEFAULT = 0.80


class LayoutSource(StrEnum):
    """Where one page's text came from — the provenance of every extracted
    value on that page. A reviewer must be able to tell native text from
    OCR from a vision re-read at a glance."""

    NATIVE_TEXT = "native_text"
    OCR = "ocr"
    VISION = "vision"


class HandwritingStatus(StrEnum):
    """What the parser knows about handwriting on a page. ``UNSUPPORTED``
    is the honest value for a backend that cannot detect handwriting at
    all (the shipped local parser): it means "not checked", never "none
    present". Only ``CONFIRMED`` (a backend that reports handwriting, or a
    human) may be shown as handwriting present."""

    NONE = "none"
    SUSPECTED = "suspected"
    CONFIRMED = "confirmed"
    UNSUPPORTED = "unsupported"


class VisionReadingStatus(StrEnum):
    """Outcome of one vision second-reader run over one page."""

    AGREEMENT = "agreement"
    DISAGREEMENT = "disagreement"
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"


class ReviewItemReason(StrEnum):
    """Why one extracted value is in the human review queue."""

    LOW_CONFIDENCE = "low_confidence"
    HANDWRITING = "handwriting"
    CHART_ESTIMATE = "chart_estimate"
    VISION_DISAGREEMENT = "vision_disagreement"


class ReviewItemStatus(StrEnum):
    PENDING = "pending"
    RESOLVED = "resolved"


class ParserBackend(StrEnum):
    """Swappable parser backends (the parser port). ``LOCAL`` is the shipped
    default and the only backend that works with what is already installed;
    every other backend is config-driven and fails fast naming exactly what
    it needs (see ``infrastructure/layout_parsers.py`` and
    ``docs/multimodal-parsing-wave7.md``)."""

    LOCAL = "local"
    DOCLING = "docling"
    LLAMAPARSE = "llamaparse"
    LANDINGAI = "landingai"
    TEXTRACT = "textract"
    DOCUMENT_AI = "document_ai"


@dataclass(frozen=True)
class BoundingBox:
    """A normalised rectangle on one page: ``(x0, y0)`` top-left,
    ``(x1, y1)`` bottom-right, each in [0, 1], origin top-left. Invalid
    boxes (inverted, out of range) are a bug, so construction refuses
    them loudly instead of persisting a box that points at nothing."""

    page_number: int
    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("BoundingBox page_number must be >= 1.")
        for name, value in (
            ("x0", self.x0),
            ("y0", self.y0),
            ("x1", self.x1),
            ("y1", self.y1),
        ):
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"BoundingBox {name}={value} is outside [0, 1].")
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError(
                f"BoundingBox is inverted or empty: ({self.x0}, {self.y0})–"
                f"({self.x1}, {self.y1})."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoundingBox:
        return cls(
            page_number=int(data["page_number"]),
            x0=float(data["x0"]),
            y0=float(data["y0"]),
            x1=float(data["x1"]),
            y1=float(data["y1"]),
        )

    @classmethod
    def full_page(cls, page_number: int) -> BoundingBox:
        """Fallback box when a value's exact span is unknown: the whole page.
        Callers must prefer a real span; this exists so a snippet is never
        silently dropped, and its full-page extent says plainly that the
        location is approximate."""
        return cls(page_number=page_number, x0=0.0, y0=0.0, x1=1.0, y1=1.0)


@dataclass(frozen=True)
class SourceSnippet:
    """The exact source of one extracted value — the DataSnipper pattern:
    the reviewer verifies in one glance, without opening the document.
    Carries page + bounding box, never just a chunk id, so a citation is a
    place in the source, not a pointer into an index."""

    page_number: int
    bbox: BoundingBox
    text: str
    block_kind: str = "text"

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "bbox": self.bbox.to_dict(),
            "text": self.text,
            "block_kind": self.block_kind,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceSnippet:
        return cls(
            page_number=int(data["page_number"]),
            bbox=BoundingBox.from_dict(data["bbox"]),
            text=str(data["text"]),
            block_kind=str(data.get("block_kind", "text")),
        )


@dataclass(frozen=True)
class LayoutCell:
    """One cell of a layout-detected table, with its own bounding box and
    confidence. ``is_empty`` is a real cell the document left blank (a gap
    in the column grid), not a missing parse — an empty cell is evidence,
    and it scores 0.0 so it is never auto-posted. ``is_merged_header``
    marks a header cell spanning several columns. ``is_chart_estimate``
    marks a value read off a chart's axes: an estimate, never a fact."""

    row: int
    col: int
    text: str
    bbox: BoundingBox
    confidence: float
    is_merged_header: bool = False
    is_empty: bool = False
    is_chart_estimate: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "col": self.col,
            "text": self.text,
            "bbox": self.bbox.to_dict(),
            "confidence": self.confidence,
            "is_merged_header": self.is_merged_header,
            "is_empty": self.is_empty,
            "is_chart_estimate": self.is_chart_estimate,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayoutCell:
        return cls(
            row=int(data["row"]),
            col=int(data["col"]),
            text=str(data["text"]),
            bbox=BoundingBox.from_dict(data["bbox"]),
            confidence=float(data["confidence"]),
            is_merged_header=bool(data.get("is_merged_header", False)),
            is_empty=bool(data.get("is_empty", False)),
            is_chart_estimate=bool(data.get("is_chart_estimate", False)),
        )


@dataclass(frozen=True)
class LayoutTable:
    """A table preserved as a table — rows of cells in reading order, with
    the table's own bounding box. ``confidence`` is the minimum cell
    confidence: one uncertain cell holds the whole table for review."""

    bbox: BoundingBox
    rows: tuple[tuple[LayoutCell, ...], ...]
    confidence: float
    header_rows: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "bbox": self.bbox.to_dict(),
            "rows": [[cell.to_dict() for cell in row] for row in self.rows],
            "confidence": self.confidence,
            "header_rows": self.header_rows,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayoutTable:
        return cls(
            bbox=BoundingBox.from_dict(data["bbox"]),
            rows=tuple(tuple(LayoutCell.from_dict(cell) for cell in row) for row in data["rows"]),
            confidence=float(data["confidence"]),
            header_rows=int(data.get("header_rows", 1)),
        )


@dataclass(frozen=True)
class LayoutBlock:
    """One block of a page in reading order: a text line, a table region,
    a chart, or handwriting. ``char_start``/``char_end`` are offsets into
    the page's reading-order text, so an extracted value's source span can
    be located to its block (and its box) by string search alone."""

    kind: str  # "text" | "table" | "chart" | "handwriting"
    text: str
    bbox: BoundingBox
    confidence: float
    char_start: int = 0
    char_end: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "bbox": self.bbox.to_dict(),
            "confidence": self.confidence,
            "char_start": self.char_start,
            "char_end": self.char_end,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayoutBlock:
        return cls(
            kind=str(data["kind"]),
            text=str(data["text"]),
            bbox=BoundingBox.from_dict(data["bbox"]),
            confidence=float(data["confidence"]),
            char_start=int(data.get("char_start", 0)),
            char_end=int(data.get("char_end", 0)),
        )


@dataclass(frozen=True)
class LayoutPage:
    """One parsed page: reading-order text, its blocks and tables, the
    source of its text, and its mean confidence. ``handwriting`` is
    ``UNSUPPORTED`` for backends that cannot detect handwriting — that
    means "not checked", never "none present"."""

    page_number: int
    source: LayoutSource
    text: str
    blocks: tuple[LayoutBlock, ...] = ()
    tables: tuple[LayoutTable, ...] = ()
    mean_confidence: float = 1.0
    handwriting: HandwritingStatus = HandwritingStatus.UNSUPPORTED

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "source": self.source.value,
            "text": self.text,
            "blocks": [block.to_dict() for block in self.blocks],
            "tables": [table.to_dict() for table in self.tables],
            "mean_confidence": self.mean_confidence,
            "handwriting": self.handwriting.value,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayoutPage:
        return cls(
            page_number=int(data["page_number"]),
            source=LayoutSource(str(data["source"])),
            text=str(data["text"]),
            blocks=tuple(LayoutBlock.from_dict(block) for block in data.get("blocks", [])),
            tables=tuple(LayoutTable.from_dict(table) for table in data.get("tables", [])),
            mean_confidence=float(data.get("mean_confidence", 1.0)),
            handwriting=HandwritingStatus(
                str(data.get("handwriting", HandwritingStatus.UNSUPPORTED.value))
            ),
        )


@dataclass(frozen=True)
class ParsedDocument:
    """The layout-aware parse of one document: pages in order, the plain
    reading-order text (what chunking and extraction run on — unchanged
    from the pre-Wave-7 text, so existing chunk offsets keep working),
    every detected table, and the parse-level rollups the service routes
    on. ``has_handwriting`` is true only when a page reports handwriting
    suspected/confirmed; ``chart_estimate_count`` counts chart-estimated
    cells across all pages."""

    backend: ParserBackend
    pages: tuple[LayoutPage, ...]
    text: str
    overall_confidence: float
    has_handwriting: bool = False
    chart_estimate_count: int = 0
    error: str | None = None

    @property
    def tables(self) -> tuple[LayoutTable, ...]:
        return tuple(table for page in self.pages for table in page.tables)

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend.value,
            "pages": [page.to_dict() for page in self.pages],
            "text": self.text,
            "overall_confidence": self.overall_confidence,
            "has_handwriting": self.has_handwriting,
            "chart_estimate_count": self.chart_estimate_count,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParsedDocument:
        return cls(
            backend=ParserBackend(str(data["backend"])),
            pages=tuple(LayoutPage.from_dict(page) for page in data.get("pages", [])),
            text=str(data.get("text", "")),
            overall_confidence=float(data.get("overall_confidence", 1.0)),
            has_handwriting=bool(data.get("has_handwriting", False)),
            chart_estimate_count=int(data.get("chart_estimate_count", 0)),
            error=data.get("error"),
        )


@dataclass(frozen=True)
class VisionDisagreement:
    """One place the vision second reading differs from the first reading.
    ``field_or_region`` names the value or region (e.g. a field name or
    "page 2, table 1, row 3"); the two values are recorded verbatim so a
    human can adjudicate without re-running either reading."""

    field_or_region: str
    first_value: str
    second_value: str
    note: str = ""


@dataclass(frozen=True)
class VisionReading:
    """One vision second-reader run over one page. This is a **second
    reading**, labelled as such everywhere it is shown — never ground
    truth. ``first_text`` is the first reading's text for the page;
    ``second_text`` is the vision model's reading (empty when the reader
    never ran). ``llm_used`` is false when no model was called (not
    configured / unavailable), so the UI and the audit trail never present
    a non-reading as a model verdict. ``model_alias`` is the Wave 1 router
    alias asked for (``audit-long-doc`` by default); empty when no call
    was attempted."""

    id: str
    document_id: str
    engagement_id: str
    page_number: int
    status: VisionReadingStatus
    model_alias: str = ""
    llm_used: bool = False
    first_text: str = ""
    second_text: str = ""
    disagreements: tuple[VisionDisagreement, ...] = ()
    note: str = ""
    created_at: datetime | None = None


@dataclass(frozen=True)
class LayoutParse:
    """The persisted record of one layout-aware parse: one row per
    document (upserted by ``document_id``, like ``ExtractionRecord``), so
    the latest parse is always the one on file. ``pages`` is the full
    parsed document; ``vision_threshold`` records the threshold that was
    in force when the parse ran, so a later threshold change does not
    rewrite history."""

    id: str
    document_id: str
    engagement_id: str
    backend: ParserBackend
    overall_confidence: float
    has_handwriting: bool
    chart_estimate_count: int
    vision_threshold: float
    parsed: ParsedDocument
    created_at: datetime
    error: str | None = None


@dataclass(frozen=True)
class ParseReviewItem:
    """One item in the human review queue: an extracted value (field,
    table cell, or whole page) that may not be auto-posted, with the
    reason, its confidence, and its source snippet so the reviewer can
    adjudicate from the queue itself. Resolution is a human decision
    (``resolution`` free text, e.g. "confirmed" / "corrected to …"),
    recorded with the resolver — never an automatic accept."""

    id: str
    document_id: str
    engagement_id: str
    item_kind: str  # "field" | "cell" | "page"
    field_name: str
    reason: ReviewItemReason
    confidence: float
    snippet: SourceSnippet | None
    status: ReviewItemStatus = ReviewItemStatus.PENDING
    resolution: str | None = None
    resolved_by: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "document_id": self.document_id,
            "engagement_id": self.engagement_id,
            "item_kind": self.item_kind,
            "field_name": self.field_name,
            "reason": self.reason.value,
            "confidence": self.confidence,
            "snippet": self.snippet.to_dict() if self.snippet else None,
            "status": self.status.value,
            "resolution": self.resolution,
            "resolved_by": self.resolved_by,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
        }
