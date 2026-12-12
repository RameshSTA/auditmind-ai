"""Layout-aware document parsing — the shipped local backend (Wave 7).

No paid vendor, no network, no new dependency: native PDF text via
pypdfium2's per-character boxes (measured glyph positions, not estimated
widths), scanned pages via pypdfium2 + Tesseract word-level OCR
(``image_to_data`` reports a box + confidence per word), and plain text as
estimated line bands. Tables are detected from the geometry — words aligned
in shared columns across consecutive lines — with merged headers (a
single-cell line spanning the table's width) and empty cells (a column gap
in a table row, scored 0.0, never silently filled).

What this backend honestly cannot do (documented, not hidden):

* **Handwriting detection** — it cannot tell handwriting from print, so
  every page reports ``handwriting="unsupported"`` ("not checked", never
  "none present"). Handwriting flags come from vendor backends or a human.
* **Chart detection** — it cannot read charts, so it reports no chart
  blocks and no chart estimates. Chart-as-table is a vendor-backend
  capability (see ``vendor_parsers.py``); chart values are estimates and
  are flagged wherever they appear.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from typing import Any

import structlog

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    OcrUnavailableError,
    UnsupportedMimeTypeError,
)
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    HandwritingStatus,
    LayoutBlock,
    LayoutCell,
    LayoutPage,
    LayoutSource,
    LayoutTable,
    ParsedDocument,
    ParserBackend,
)

logger = structlog.get_logger(__name__)

#: Native-PDF text confidence: the text layer is the document's own text,
#: so a word read from it scores 0.99 (not 1.0 — the layer itself can be
#: wrong, e.g. a mis-encoded font, and 1.0 would claim certainty).
NATIVE_WORD_CONFIDENCE = 0.99

#: Two words belong to the same line when their baselines are within half
#: the larger font size of each other.
_LINE_TOLERANCE_FACTOR = 0.5

#: Two word edges belong to the same table column when they are within
#: this many PDF points of each other. Real tables align within 1–2pt;
#: 6pt leaves room for renderer jitter without letting unrelated words
#: that merely sit near each other (e.g. consecutive label + value words
#: on left-aligned body lines) count as a shared column.
_COLUMN_TOLERANCE_PT = 6.0

#: A table needs at least this many consecutive lines sharing at least this
#: many columns — a single two-column line is a label + value, not a table.
_MIN_TABLE_LINES = 2
_MIN_TABLE_COLUMNS = 2

#: A single-cell line spanning at least this fraction of the page width,
#: directly above a table, is its merged header.
_MERGED_HEADER_MIN_WIDTH = 0.6


class _HtmlTextStripper(HTMLParser):
    """Visible-text extractor for HTML layout input (stdlib only)."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self._parts.append(data.strip())

    def text(self) -> str:
        return "\n".join(self._parts)


def _strip_html_to_text(content: bytes) -> bytes:
    """HTML bytes → plain-text bytes (tags stripped), for layout input."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentParsingError(f"Could not decode HTML content as UTF-8: {exc}") from exc
    stripper = _HtmlTextStripper()
    try:
        stripper.feed(text)
    except Exception as exc:
        raise DocumentParsingError(f"HTML could not be parsed: {exc}") from exc
    return stripper.text().encode("utf-8")


@dataclass
class _Word:
    """One word with a normalised bounding box and a confidence — the unit
    lines, blocks, and tables are all built from."""

    text: str
    bbox: BoundingBox
    confidence: float
    # PDF points (un-normalised) — kept for line/column clustering, which
    # works in points, not in normalised coordinates.
    x0_pt: float
    x1_pt: float
    baseline_pt: float
    font_size: float


def _line_key(word: _Word) -> float:
    return word.baseline_pt


def _group_lines(words: list[_Word]) -> list[list[_Word]]:
    """Groups words into lines by baseline proximity, top of page first.
    Words inside a line are ordered left to right."""
    if not words:
        return []
    ordered = sorted(words, key=lambda w: (-w.baseline_pt, w.x0_pt))
    lines: list[list[_Word]] = []
    for word in ordered:
        placed = False
        for line in lines:
            tolerance = max(word.font_size, line[0].font_size) * _LINE_TOLERANCE_FACTOR
            if abs(_line_key(word) - _line_key(line[0])) <= tolerance:
                line.append(word)
                placed = True
                break
        if not placed:
            lines.append([word])
    for line in lines:
        line.sort(key=lambda w: w.x0_pt)
    lines.sort(key=lambda line: -line[0].baseline_pt)
    return lines


def _line_bbox(line: list[_Word]) -> BoundingBox:
    page = line[0].bbox.page_number
    return BoundingBox(
        page_number=page,
        x0=min(w.bbox.x0 for w in line),
        y0=min(w.bbox.y0 for w in line),
        x1=max(w.bbox.x1 for w in line),
        y1=max(w.bbox.y1 for w in line),
    )


def _line_text(line: list[_Word]) -> str:
    return " ".join(w.text for w in line)


def _aligned_edges(lines: list[list[_Word]], *, right_edge: bool) -> list[float]:
    """Column edges that actually recur: an edge (left or right) counts as
    a column only when words on at least two different lines share it
    within ``_COLUMN_TOLERANCE_PT``. A left-aligned invoice body shares
    only its left margin, so it is one column, not a table — alignment
    across lines is what makes a table a table."""
    edges: list[tuple[float, int]] = []
    for line_index, line in enumerate(lines):
        for word in line:
            edges.append((word.x1_pt if right_edge else word.x0_pt, line_index))
    edges.sort()
    columns: list[float] = []
    cluster: list[tuple[float, int]] = []
    for edge in edges:
        if cluster and abs(edge[0] - cluster[0][0]) > _COLUMN_TOLERANCE_PT:
            if len({line for _, line in cluster}) >= 2:
                columns.append(sum(e for e, _ in cluster) / len(cluster))
            cluster = []
        cluster.append(edge)
    if cluster and len({line for _, line in cluster}) >= 2:
        columns.append(sum(e for e, _ in cluster) / len(cluster))
    return columns


def _line_columns(
    line: list[_Word], left_columns: list[float], right_columns: list[float]
) -> list[tuple[str, int]]:
    """Which columns one line occupies, as (``"L"``/``"R"``, index) identities:
    a word belongs to a column only when its edge is *within tolerance of*
    that column's edge — the nearest such column wins. A word merely
    sitting to the right of a column (the usual case for the second word of
    a left-aligned body line) belongs to no column at all, which is what
    keeps ordinary prose from being detected as a table. Right-aligned
    values such as amounts match right-edge columns the same way."""
    found: list[tuple[str, int]] = []
    for word in line:
        left = [
            (abs(word.x0_pt - edge), i)
            for i, edge in enumerate(left_columns)
            if abs(word.x0_pt - edge) <= _COLUMN_TOLERANCE_PT
        ]
        if left:
            col = ("L", min(left)[1])
            if col not in found:
                found.append(col)
            continue
        right = [
            (abs(word.x1_pt - edge), i)
            for i, edge in enumerate(right_columns)
            if abs(word.x1_pt - edge) <= _COLUMN_TOLERANCE_PT
        ]
        if right:
            col = ("R", min(right)[1])
            if col not in found:
                found.append(col)
    return sorted(found)


def _detect_tables(
    lines: list[list[_Word]], *, page_number: int
) -> tuple[list[LayoutTable], set[int], dict[int, LayoutTable]]:
    """Detects tables from line/column geometry. Returns the tables, the
    set of line indexes consumed by them (header + rows), and a
    line-index → table map, so the caller does not also emit those lines
    as plain text blocks.

    A run of >= ``_MIN_TABLE_LINES`` consecutive lines, each occupying >=
    ``_MIN_TABLE_COLUMNS`` columns with at least two columns shared across
    the run, is a table. A single-cell line directly above the run that
    spans >= 60% of the page width is its merged header. A column with no
    word on a row is an empty cell (confidence 0.0)."""
    if len(lines) < _MIN_TABLE_LINES:
        return [], set(), {}
    left_columns = _aligned_edges(lines, right_edge=False)
    right_columns = _aligned_edges(lines, right_edge=True)
    line_cols = [_line_columns(line, left_columns, right_columns) for line in lines]
    tables: list[LayoutTable] = []
    consumed: set[int] = set()
    line_table: dict[int, LayoutTable] = {}
    index = 0
    while index < len(lines):
        if len(line_cols[index]) < _MIN_TABLE_COLUMNS:
            index += 1
            continue
        shared = set(line_cols[index])
        end = index + 1
        while end < len(lines):
            if len(line_cols[end]) < _MIN_TABLE_COLUMNS:
                break
            # Only shrink the shared set when the candidate line keeps at
            # least two shared columns: intersecting first and then
            # breaking would let the *next* line's columns leak into this
            # run's shared set (a run of two lines sharing one column
            # would be built with that one column).
            narrowed = shared & set(line_cols[end])
            if len(narrowed) < _MIN_TABLE_COLUMNS:
                break
            shared = narrowed
            end += 1
        run = lines[index:end]
        if len(run) < _MIN_TABLE_LINES:
            index += 1
            continue
        # Columns of this table: the columns occupied on at least two lines
        # of the run, in order. The run was *detected* by the columns shared
        # across it, but the table's columns are the union over the run —
        # a row that leaves a column blank (an empty cell) must not delete
        # that column from the whole table, or the blank column's values on
        # other rows collapse into their neighbour.
        column_lines: dict[tuple[str, int], int] = {}
        for line_index in range(index, end):
            for col in set(line_cols[line_index]):
                column_lines[col] = column_lines.get(col, 0) + 1
        table_cols = sorted(col for col, count in column_lines.items() if count >= 2)
        if len(table_cols) < _MIN_TABLE_COLUMNS:
            index += 1
            continue
        header_rows = 0
        rows: list[tuple[LayoutCell, ...]] = []
        first_row_index = index
        data_lines = run
        # Case A — the run's first line is itself the merged header: one
        # continuous line of text (no column gap — consecutive words are a
        # space apart, not a column apart) spanning most of the page width,
        # with at least two table rows after it. A wide title line above a
        # table qualifies by geometry alone, even when two of its words
        # happen to coincide with table columns (which is also what put it
        # in the run in the first place).
        first_line = lines[index]
        first_bbox = _line_bbox(first_line)
        first_gaps = [
            first_line[i + 1].x0_pt - first_line[i].x1_pt for i in range(len(first_line) - 1)
        ]
        first_continuous = not first_gaps or max(first_gaps) <= 10.0
        if (
            first_continuous
            and first_bbox.x1 - first_bbox.x0 >= _MERGED_HEADER_MIN_WIDTH
            and len(run) - 1 >= _MIN_TABLE_LINES
        ):
            header_rows = 1
            rows.append(
                (
                    LayoutCell(
                        row=0,
                        col=0,
                        text=_line_text(first_line),
                        bbox=first_bbox,
                        confidence=first_line[0].confidence,
                        is_merged_header=True,
                    ),
                )
            )
            data_lines = run[1:]
        # Case B — the merged header is the line directly above the run
        # (not part of it): same continuity + width test.
        elif index > 0:
            header_line = lines[index - 1]
            header_bbox = _line_bbox(header_line)
            gaps = [
                header_line[i + 1].x0_pt - header_line[i].x1_pt for i in range(len(header_line) - 1)
            ]
            continuous = not gaps or max(gaps) <= 10.0
            if continuous and header_bbox.x1 - header_bbox.x0 >= _MERGED_HEADER_MIN_WIDTH:
                header_rows = 1
                first_row_index = index - 1
                rows.append(
                    (
                        LayoutCell(
                            row=0,
                            col=0,
                            text=_line_text(header_line),
                            bbox=header_bbox,
                            confidence=header_line[0].confidence,
                            is_merged_header=True,
                        ),
                    )
                )
        for row_offset, line in enumerate(data_lines):
            row_index = row_offset + header_rows
            cells: list[LayoutCell] = []
            # Every word on the line belongs to exactly one cell: the
            # table column it maps to exactly, or — for words between
            # columns (e.g. the label "Number:" in "Invoice Number:
            # INV-10456") — the nearest table column by edge distance. A
            # table row must never silently drop words: the table is a
            # *presentation* of the line, not a filter over it.
            assigned: dict[tuple[str, int], list[_Word]] = {col: [] for col in table_cols}
            for word in line:
                exact = _line_columns([word], left_columns, right_columns)
                target: tuple[str, int] | None = None
                if exact and exact[0] in table_cols:
                    target = exact[0]
                else:
                    best: tuple[str, int] | None = None
                    best_distance: float | None = None
                    for col in table_cols:
                        kind, col_index = col
                        edges = left_columns if kind == "L" else right_columns
                        point = word.x0_pt if kind == "L" else word.x1_pt
                        distance = abs(point - edges[col_index])
                        if best_distance is None or distance < best_distance:
                            best = col
                            best_distance = distance
                    target = best
                if target is not None:
                    assigned[target].append(word)
            for col_pos, col in enumerate(table_cols):
                words = assigned[col]
                if words:
                    cell_bbox = BoundingBox(
                        page_number=page_number,
                        x0=min(w.bbox.x0 for w in words),
                        y0=min(w.bbox.y0 for w in words),
                        x1=max(w.bbox.x1 for w in words),
                        y1=max(w.bbox.y1 for w in words),
                    )
                    cells.append(
                        LayoutCell(
                            row=row_index,
                            col=col_pos,
                            text=" ".join(w.text for w in words),
                            bbox=cell_bbox,
                            confidence=min(w.confidence for w in words),
                        )
                    )
                else:
                    # Empty cell: the column gap on this row. Its box spans
                    # the column (to the next column, or the line's right
                    # edge) at this row's height — a blank with a location.
                    y0 = min(w.bbox.y0 for w in line)
                    y1 = max(w.bbox.y1 for w in line)
                    left = line[0].bbox.x0
                    right = line[-1].bbox.x1
                    span = (right - left) / max(len(table_cols), 1)
                    cell_x0 = left + span * col_pos
                    cells.append(
                        LayoutCell(
                            row=row_index,
                            col=col_pos,
                            text="",
                            bbox=BoundingBox(
                                page_number=page_number,
                                x0=cell_x0,
                                y0=y0,
                                x1=min(cell_x0 + span, right),
                                y1=y1,
                            ),
                            confidence=0.0,
                            is_empty=True,
                        )
                    )
            rows.append(tuple(cells))
        all_cells = [cell for row in rows for cell in row]
        table_bbox = BoundingBox(
            page_number=page_number,
            x0=min(c.bbox.x0 for c in all_cells),
            y0=min(c.bbox.y0 for c in all_cells),
            x1=max(c.bbox.x1 for c in all_cells),
            y1=max(c.bbox.y1 for c in all_cells),
        )
        non_empty = [c.confidence for c in all_cells if not c.is_empty]
        table = LayoutTable(
            bbox=table_bbox,
            rows=tuple(rows),
            confidence=min(non_empty) if non_empty else 0.0,
            header_rows=header_rows,
        )
        tables.append(table)
        for line_index in range(first_row_index, end):
            consumed.add(line_index)
            line_table[line_index] = table
        index = end
    return tables, consumed, line_table


def _words_to_page(
    words: list[_Word],
    *,
    page_number: int,
    source: LayoutSource,
) -> LayoutPage:
    """Builds one page from its words: lines in reading order (top to
    bottom, left to right), tables detected from the geometry, blocks for
    the remaining lines, and the page's mean word confidence."""
    lines = _group_lines(words)
    tables, consumed, line_table = _detect_tables(lines, page_number=page_number)
    blocks: list[LayoutBlock] = []
    page_text_parts: list[str] = []
    char_offset = 0
    for line_index, line in enumerate(lines):
        text = _line_text(line)
        if line_index in consumed:
            # Table lines still belong in the reading-order text (chunking
            # and extraction run on it), as a table block, not a text block.
            table = line_table.get(line_index)
            if table is not None:
                blocks.append(
                    LayoutBlock(
                        kind="table",
                        text=text,
                        bbox=_line_bbox(line),
                        confidence=table.confidence,
                        char_start=char_offset,
                        char_end=char_offset + len(text),
                    )
                )
        else:
            blocks.append(
                LayoutBlock(
                    kind="text",
                    text=text,
                    bbox=_line_bbox(line),
                    confidence=min(w.confidence for w in line),
                    char_start=char_offset,
                    char_end=char_offset + len(text),
                )
            )
        page_text_parts.append(text)
        char_offset += len(text) + 1  # +1 for the "\n" join
    page_text = "\n".join(page_text_parts)
    confidences = [w.confidence for w in words]
    mean_confidence = sum(confidences) / len(confidences) if confidences else 1.0
    return LayoutPage(
        page_number=page_number,
        source=source,
        text=page_text,
        blocks=tuple(blocks),
        tables=tuple(tables),
        mean_confidence=mean_confidence,
        handwriting=HandwritingStatus.UNSUPPORTED,
    )


class TesseractLayoutOcr:
    """Word-level OCR via ``pytesseract.image_to_data``: one word per row
    with its pixel box and Tesseract confidence (0–100). A missing
    tesseract binary or pytesseract raises ``OcrUnavailableError`` — a
    deployment problem, named as such, never a silently empty page."""

    def extract_words(self, image_png: bytes, *, page_number: int) -> tuple[list[_Word], int, int]:
        try:
            import pytesseract
            from PIL import Image
        except ImportError as exc:
            raise OcrUnavailableError(
                "Word-level OCR needs pytesseract and Pillow: install them "
                "in the deployment image (see docs/multimodal-parsing-wave7.md)."
            ) from exc
        try:
            image = Image.open(BytesIO(image_png))
            width, height = image.size
            data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
        except Exception as exc:
            raise OcrUnavailableError(f"OCR could not run on this page image: {exc}") from exc
        words: list[_Word] = []
        count = len(data.get("text", []))
        for i in range(count):
            text = str(data["text"][i]).strip()
            if not text:
                continue
            try:
                left = float(data["left"][i])
                top = float(data["top"][i])
                word_w = float(data["width"][i])
                word_h = float(data["height"][i])
                conf = float(data["conf"][i])
            except (ValueError, TypeError, KeyError):
                continue
            if width <= 0 or height <= 0:
                continue
            confidence = max(0.0, min(1.0, conf / 100.0)) if conf >= 0 else 0.0
            words.append(
                _Word(
                    text=text,
                    bbox=BoundingBox(
                        page_number=page_number,
                        x0=max(0.0, left / width),
                        y0=max(0.0, top / height),
                        x1=min(1.0, (left + word_w) / width),
                        y1=min(1.0, (top + word_h) / height),
                    ),
                    confidence=confidence,
                    x0_pt=left,
                    x1_pt=left + word_w,
                    baseline_pt=float(height) - top,
                    font_size=max(word_h, 1.0),
                )
            )
        return words, width, height


class LocalLayoutParser:
    """The shipped layout parser: native PDF text layer first (pypdf
    visitor positions), scanned/image-only pages via OCR with layout
    (pypdfium2 render + word-level Tesseract), plain text as estimated
    line bands. Satisfies ``domain.ports.LayoutParser`` with
    ``backend == ParserBackend.LOCAL``."""

    _SUPPORTED_MIME_TYPES = frozenset(
        {
            "text/plain",
            "text/markdown",
            "text/html",
            "text/csv",
            "application/pdf",
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/tiff",
            "image/bmp",
        }
    )

    def __init__(self, ocr: TesseractLayoutOcr | None = None) -> None:
        self._ocr = ocr or TesseractLayoutOcr()

    @property
    def backend(self) -> ParserBackend:
        return ParserBackend.LOCAL

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        if mime_type in {"text/plain", "text/markdown", "text/csv"}:
            return self._parse_plain_text(content)
        if mime_type == "text/html":
            return self._parse_plain_text(_strip_html_to_text(content))
        if mime_type == "application/pdf":
            return self._parse_pdf(content)
        if mime_type.startswith("image/"):
            return self._parse_image(content)
        raise UnsupportedMimeTypeError(f"No layout parser available for mime type '{mime_type}'.")

    def _parse_image(self, content: bytes) -> ParsedDocument:
        """One image is one page: normalise (EXIF orientation + deskew)
        then word-level OCR with layout — the same words the plain-text
        image parser OCRs, now with per-word boxes + confidence, so image
        content is citable (page + bbox) exactly like a PDF page. OCR
        that finds no words is a parse failure, never a silently empty
        page."""
        from auditmind_api.ingestion.infrastructure.image_processing import (
            normalise_image,
        )

        png_bytes, _deskew_applied, _exif = normalise_image(content)
        words, _width, _height = self._ocr.extract_words(png_bytes, page_number=1)
        if not words:
            raise DocumentParsingError("Page 1: OCR ran on this image and found no text.")
        page = _words_to_page(words, page_number=1, source=LayoutSource.OCR)
        return ParsedDocument(
            backend=ParserBackend.LOCAL,
            pages=(page,),
            text=page.text,
            overall_confidence=page.mean_confidence,
        )

    def _parse_plain_text(self, content: bytes) -> ParsedDocument:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentParsingError(f"Could not decode text content as UTF-8: {exc}") from exc
        lines = [line for line in text.splitlines() if line.strip()]
        blocks: list[LayoutBlock] = []
        char_offset = 0
        total = max(len(lines), 1)
        for index, line in enumerate(lines):
            stripped = line.strip()
            # Plain text has no measured boxes: each line gets its band of
            # the page (estimated, not measured — the docstring says so).
            bbox = BoundingBox(
                page_number=1,
                x0=0.0,
                y0=index / total,
                x1=1.0,
                y1=(index + 1) / total,
            )
            start = text.find(stripped, char_offset)
            start = start if start >= 0 else char_offset
            blocks.append(
                LayoutBlock(
                    kind="text",
                    text=stripped,
                    bbox=bbox,
                    confidence=NATIVE_WORD_CONFIDENCE,
                    char_start=start,
                    char_end=start + len(stripped),
                )
            )
            char_offset = start + len(stripped)
        page = LayoutPage(
            page_number=1,
            source=LayoutSource.NATIVE_TEXT,
            text=text,
            blocks=tuple(blocks),
            tables=(),
            mean_confidence=NATIVE_WORD_CONFIDENCE,
            handwriting=HandwritingStatus.UNSUPPORTED,
        )
        return ParsedDocument(
            backend=ParserBackend.LOCAL,
            pages=(page,),
            text=text,
            overall_confidence=NATIVE_WORD_CONFIDENCE,
        )

    def _parse_pdf(self, content: bytes) -> ParsedDocument:
        """Native text via pypdfium2 character boxes (measured glyph
        positions), falling back per-page to OCR when a page has no native
        text at all. A PDF pypdfium2 cannot open is a parse failure, not
        an empty document."""
        try:
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(BytesIO(content))
            page_count = len(document)
        except Exception as exc:
            raise DocumentParsingError(
                "PDF could not be read for layout parsing (pypdfium2): " f"{exc}"
            ) from exc
        pages: list[LayoutPage] = []
        for page_number in range(1, page_count + 1):
            words = self._native_words(document, page_number)
            if words:
                pages.append(
                    _words_to_page(words, page_number=page_number, source=LayoutSource.NATIVE_TEXT)
                )
            else:
                pages.append(self._ocr_page(content, page_number))
        text = "\n\n".join(page.text for page in pages)
        confidences = [page.mean_confidence for page in pages if page.blocks]
        overall = sum(confidences) / len(confidences) if confidences else 1.0
        return ParsedDocument(
            backend=ParserBackend.LOCAL,
            pages=tuple(pages),
            text=text,
            overall_confidence=overall,
        )

    def _native_words(self, document: Any, page_number: int) -> list[_Word]:
        """Reads one page's native text as words from pypdfium2 character
        boxes: characters on the same baseline with a small gap join into
        a word; a space character or a wide gap breaks it. Character boxes
        are measured glyph positions in PDF points — the word boxes built
        from them are measured, not estimated."""
        page = document[page_number - 1]
        width, height = page.get_size()
        textpage = page.get_textpage()
        chars: list[tuple[str, float, float, float, float]] = []
        for index in range(textpage.count_chars()):
            char = textpage.get_text_range(index, 1)
            left, bottom, right, top = textpage.get_charbox(index)
            chars.append((char, float(left), float(bottom), float(right), float(top)))
        words: list[_Word] = []
        current: list[tuple[str, float, float, float, float]] = []

        def _flush() -> None:
            if not current:
                return
            text = "".join(c[0] for c in current)
            left = min(c[1] for c in current)
            bottom = min(c[2] for c in current)
            right = max(c[3] for c in current)
            top = max(c[4] for c in current)
            height_pt = max(top - bottom, 1.0)
            words.append(
                _Word(
                    text=text,
                    bbox=BoundingBox(
                        page_number=page_number,
                        x0=max(0.0, min(1.0, left / width)) if width else 0.0,
                        y0=max(0.0, min(1.0, 1.0 - top / height)) if height else 0.0,
                        x1=max(0.0, min(1.0, right / width)) if width else 0.0,
                        y1=max(0.0, min(1.0, 1.0 - bottom / height)) if height else 0.0,
                    ),
                    confidence=NATIVE_WORD_CONFIDENCE,
                    x0_pt=left,
                    x1_pt=right,
                    baseline_pt=bottom,
                    font_size=height_pt,
                )
            )

        for char, left, bottom, right, top in chars:
            if char.isspace():
                _flush()
                current = []
                continue
            if current:
                prev = current[-1]
                gap = left - prev[3]
                # The split threshold is half the tallest glyph in the word
                # so far — a narrow glyph such as "." (1.3pt tall, 3.4pt
                # gap after "1" in "$2,321.70") must not split the word,
                # while a real inter-word space (a space character, handled
                # above) always does.
                word_height = max(c[4] - c[2] for c in current)
                same_line = abs(bottom - prev[2]) <= word_height * _LINE_TOLERANCE_FACTOR
                if not same_line or gap > word_height * 0.5:
                    _flush()
                    current = []
            current.append((char, left, bottom, right, top))
        _flush()
        return words

    def _ocr_page(self, content: bytes, page_number: int) -> LayoutPage:
        """Renders one scanned page and OCRs it with layout. A page with
        no native text and no working OCR fails loudly — never as a
        silently empty, misleadingly "successful" page."""
        image_png = self.render_page_image(content=content, page_number=page_number)
        if image_png is None:
            raise DocumentParsingError(
                f"Page {page_number} has no extractable text — this may be a "
                "scanned, image-only page, which requires OCR. No OCR backend "
                "is wired in this deployment."
            )
        words, _width, _height = self._ocr.extract_words(image_png, page_number=page_number)
        if not words:
            raise DocumentParsingError(f"Page {page_number}: OCR ran and found no text.")
        return _words_to_page(words, page_number=page_number, source=LayoutSource.OCR)

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        """Renders one PDF page (1-based) to PNG via pypdfium2, or returns
        the image itself (normalised to PNG) for image evidence — so the
        vision second reader can be handed the photographed page. Returns
        ``None`` when rendering is unavailable — the caller treats ``None``
        as "no image", never as an error to paper over."""
        # Image evidence: the "page" is the image itself, normalised to
        # PNG — so the vision second reader gets the photographed page.
        try:
            from auditmind_api.ingestion.infrastructure.image_processing import (
                normalise_image,
            )

            png_bytes, _deskew_applied, _exif = normalise_image(content)
            return png_bytes if page_number == 1 else None
        except Exception:
            logger.debug("page_image_normalise_failed", exc_info=True)
        try:
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(BytesIO(content))
            if page_number < 1 or page_number > len(document):
                return None
            page = document[page_number - 1]
            bitmap = page.render(scale=2).to_pil()
            buffer = BytesIO()
            bitmap.save(buffer, format="PNG")
            return buffer.getvalue()
        except Exception:
            return None

    def render_image(self, *, content: bytes) -> bytes | None:
        """Normalised PNG for image evidence, or ``None`` when the bytes
        are not a readable image."""
        try:
            from auditmind_api.ingestion.infrastructure.image_processing import (
                normalise_image,
            )

            png_bytes, _deskew_applied, _exif = normalise_image(content)
            return png_bytes
        except Exception:
            return None
