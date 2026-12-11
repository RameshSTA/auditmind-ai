"""Document parsers, simplified to what's implementable with pure-Python libraries — no Azure
Document Intelligence or Docling network dependency. The ``ParserRouter`` shape is deliberately
generic, so replacing a parser with a real Document Intelligence/Docling adapter later is a swap,
not a redesign.

Wave A adds the unified ingestion path: images (OCR via the existing
Tesseract adapter), DOCX (stdlib ZIP + XML — no new dependency), XLSX
(openpyxl, already a dependency), CSV, Markdown, HTML and EML (all
stdlib), alongside the pre-existing PDF + plain text. Every parser fails
loudly on bytes it cannot read — an unreadable file is a failed
document, never a silently empty one.
"""

from __future__ import annotations

import csv
import email
import email.policy
import zipfile
from html.parser import HTMLParser
from io import BytesIO, StringIO
from typing import Protocol

import structlog
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    OcrUnavailableError,
    UnsupportedMimeTypeError,
)
from auditmind_api.ingestion.application.formats import IMAGE_MIME_TYPES
from auditmind_api.ingestion.domain.ports import OcrTextExtractor
from auditmind_api.ingestion.infrastructure.image_processing import normalise_image
from auditmind_api.ingestion.infrastructure.ocr import TesseractOcrExtractor

logger = structlog.get_logger(__name__)


class _FormatParser(Protocol):
    """Per-format parser shape — an infrastructure-internal detail. The application layer
    depends only on ``domain.ports.ParserRouter``'s ``parse(mime_type=..., content=...)``
    signature and never needs to know a router is composed of several of these."""

    def can_parse(self, mime_type: str) -> bool: ...
    def parse(self, content: bytes) -> str: ...


class PlainTextParser:
    """Handles ``text/plain`` uploads — the trivial case, included because it costs nothing and
    is exactly the common case for exported email bodies and policy text dumps."""

    _SUPPORTED_MIME_TYPES = frozenset({"text/plain"})

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentParsingError(f"Could not decode text content as UTF-8: {exc}") from exc


class PyPdfParser:
    """Handles ``application/pdf`` uploads with native text layers, falling
    back to OCR for scanned, image-only pages.

    Extracts native PDF text first; only when *no* page yields text does it
    render pages to images (pypdfium2) and OCR them (the injected
    ``ocr_extractor``). A scanned PDF in a deployment without OCR still fails
    loudly — as a parsing failure naming the missing backend, never as a
    silently empty, misleadingly "successful" document.
    """

    _SUPPORTED_MIME_TYPES = frozenset({"application/pdf"})

    def __init__(self, ocr_extractor: OcrTextExtractor | None = None) -> None:
        self._ocr_extractor = ocr_extractor

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            reader = PdfReader(BytesIO(content))
            pages_text = [page.extract_text() or "" for page in reader.pages]
        except PdfReadError as exc:
            raise DocumentParsingError(f"PDF could not be read: {exc}") from exc

        combined = "\n\n".join(p for p in pages_text if p.strip())
        if combined.strip():
            return combined
        return self._ocr_fallback(content)

    def _ocr_fallback(self, content: bytes) -> str:
        """Renders every page to an image and OCRs it. Raises
        ``OcrUnavailableError`` (a ``DocumentParsingError``) when no OCR
        backend is wired or installed, and ``DocumentParsingError`` when OCR
        runs but finds no text on any page."""
        if self._ocr_extractor is None:
            raise DocumentParsingError(
                "No extractable text found — this may be a scanned, image-only PDF, "
                "which requires OCR. No OCR backend is wired in this deployment."
            )
        try:
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(BytesIO(content))
            page_texts = []
            for page in document:
                bitmap = page.render(scale=2).to_pil()
                buffer = BytesIO()
                bitmap.save(buffer, format="PNG")
                page_texts.append(self._ocr_extractor.extract_text(buffer.getvalue()))
        except OcrUnavailableError:
            raise
        except Exception as exc:
            raise DocumentParsingError(f"Scanned PDF could not be rendered for OCR: {exc}") from exc
        combined = "\n\n".join(p for p in page_texts if p.strip())
        if not combined.strip():
            raise DocumentParsingError(
                "No extractable text found — OCR ran on every page and found no text."
            )
        return combined


class MarkdownParser:
    """Handles ``text/markdown`` — Markdown is already readable text, so
    the parse is a UTF-8 decode; headings and lists survive as text for
    chunking and extraction."""

    _SUPPORTED_MIME_TYPES = frozenset({"text/markdown"})

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentParsingError(
                f"Could not decode Markdown content as UTF-8: {exc}"
            ) from exc


class _TextStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self._parts.append(data.strip())

    def text(self) -> str:
        return "\n".join(self._parts)


class HtmlParser:
    """Handles ``text/html`` — strips tags (stdlib ``html.parser``) and
    returns the visible text, one block per line."""

    _SUPPORTED_MIME_TYPES = frozenset({"text/html"})

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentParsingError(f"Could not decode HTML content as UTF-8: {exc}") from exc
        stripper = _TextStripper()
        try:
            stripper.feed(text)
        except Exception as exc:
            raise DocumentParsingError(f"HTML could not be parsed: {exc}") from exc
        parsed = stripper.text()
        if not parsed.strip():
            raise DocumentParsingError("No extractable text found in this HTML document.")
        return parsed


class CsvParser:
    """Handles ``text/csv`` — validates the bytes as CSV (stdlib ``csv``)
    and returns the rows as text, one row per line, cells joined with
    ``" | "`` so a row's fields stay distinguishable in chunks."""

    _SUPPORTED_MIME_TYPES = frozenset({"text/csv"})

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DocumentParsingError(f"Could not decode CSV content as UTF-8: {exc}") from exc
        try:
            rows = list(csv.reader(StringIO(text)))
        except csv.Error as exc:
            raise DocumentParsingError(f"CSV could not be parsed: {exc}") from exc
        lines = [
            " | ".join(cell.strip() for cell in row) for row in rows if any(c.strip() for c in row)
        ]
        if not lines:
            raise DocumentParsingError("No extractable text found in this CSV file.")
        return "\n".join(lines)


class DocxParser:
    """Handles ``.docx`` — a DOCX file is a ZIP of XML (stdlib
    ``zipfile`` + ``xml.etree``), so no new dependency is needed:
    paragraphs (``w:t`` runs) from ``word/document.xml``, in order, plus
    table cells in reading order. A file that is not a valid DOCX ZIP
    fails loudly."""

    _SUPPORTED_MIME_TYPES = frozenset(
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    )
    _WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                xml_bytes = archive.read("word/document.xml")
        except (zipfile.BadZipFile, KeyError) as exc:
            raise DocumentParsingError(
                f"DOCX could not be read (not a valid .docx file): {exc}"
            ) from exc
        try:
            # defusedxml refuses entity expansion and external entities, so an uploaded .docx
            # cannot run an XML bomb or read local files through its document.xml.
            root = SafeElementTree.fromstring(xml_bytes)
        except (SafeElementTree.ParseError, DefusedXmlException) as exc:
            raise DocumentParsingError(f"DOCX document XML could not be parsed: {exc}") from exc
        paragraphs: list[str] = []
        for paragraph in root.iter(f"{self._WORD_NS}p"):
            runs = [node.text or "" for node in paragraph.iter(f"{self._WORD_NS}t")]
            text = "".join(runs).strip()
            if text:
                paragraphs.append(text)
        if not paragraphs:
            raise DocumentParsingError("No extractable text found in this DOCX file.")
        return "\n".join(paragraphs)


class XlsxParser:
    """Handles ``.xlsx`` via openpyxl (already a dependency): every sheet
    in order, rows as text, cells joined with ``" | "``. Values are
    rendered as they appear (``data_only=True`` reads stored values, not
    formulas)."""

    _SUPPORTED_MIME_TYPES = frozenset(
        {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    )

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise DocumentParsingError(
                "XLSX parsing needs openpyxl: install it in the deployment image."
            ) from exc
        try:
            workbook = load_workbook(BytesIO(content), data_only=True, read_only=True)
        except Exception as exc:
            raise DocumentParsingError(f"XLSX could not be read: {exc}") from exc
        lines: list[str] = []
        try:
            for sheet in workbook.worksheets:
                lines.append(f"[Sheet: {sheet.title}]")
                for row in sheet.iter_rows(values_only=True):
                    cells = ["" if cell is None else str(cell).strip() for cell in row]
                    if any(cells):
                        lines.append(" | ".join(cells))
        except Exception as exc:
            raise DocumentParsingError(f"XLSX rows could not be read: {exc}") from exc
        finally:
            workbook.close()
        body = "\n".join(line for line in lines if line.strip())
        if not body.strip():
            raise DocumentParsingError("No extractable text found in this XLSX file.")
        return body


class EmlParser:
    """Handles ``message/rfc822`` (.eml) via the stdlib ``email`` package:
    headers (From / To / Subject / Date) plus every ``text/plain`` part
    (and ``text/html`` parts stripped to text) in order. Attachments are
    not ingested from here — an attachment is its own upload (or a ZIP
    member), so it keeps its own provenance hash."""

    _SUPPORTED_MIME_TYPES = frozenset({"message/rfc822"})

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in self._SUPPORTED_MIME_TYPES

    def parse(self, content: bytes) -> str:
        try:
            message = email.message_from_bytes(content, policy=email.policy.default)
        except Exception as exc:
            raise DocumentParsingError(f"Email could not be read: {exc}") from exc
        lines: list[str] = []
        for header in ("From", "To", "Subject", "Date"):
            value = message.get(header)
            if value:
                lines.append(f"{header}: {value}")
        for part in message.walk():
            content_type = part.get_content_type()
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                logger.debug("eml_part_payload_failed", exc_info=True)
                continue
            if payload is None or not isinstance(payload, bytes | bytearray):
                continue
            try:
                text = bytes(payload).decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:
                logger.debug("eml_part_decode_failed", exc_info=True)
                continue
            if content_type == "text/plain":
                if text.strip():
                    lines.append(text.strip())
            elif content_type == "text/html":
                stripper = _TextStripper()
                try:
                    stripper.feed(text)
                except Exception:
                    logger.debug("eml_html_strip_failed", exc_info=True)
                    continue
                stripped = stripper.text()
                if stripped.strip():
                    lines.append(stripped)
        if not lines:
            raise DocumentParsingError("No extractable text found in this email.")
        return "\n\n".join(lines)


class ImageParser:
    """Handles image evidence (PNG, JPG/JPEG, WebP, TIFF, BMP) — Wave A.

    Normalises the image to PNG (EXIF orientation + best-effort deskew,
    see ``image_processing``) and OCRs it through the injected extractor
    — the same Tesseract path scanned PDFs already use. A missing OCR
    backend is a loud ``OcrUnavailableError`` (never a silent empty
    result), and OCR that finds no text is a parse failure, not a
    "successful" empty document."""

    def __init__(self, ocr_extractor: OcrTextExtractor | None = None) -> None:
        self._ocr_extractor = ocr_extractor

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in IMAGE_MIME_TYPES

    def parse(self, content: bytes) -> str:
        if self._ocr_extractor is None:
            raise OcrUnavailableError(
                "This image needs OCR and no OCR backend is wired in this "
                "deployment. Install the `tesseract-ocr` system package."
            )
        png_bytes, _deskew_applied, _exif = normalise_image(content)
        text = self._ocr_extractor.extract_text(png_bytes)
        if not text.strip():
            raise DocumentParsingError(
                "No extractable text found — OCR ran on this image and found no text."
            )
        return text


class ParserRouter:
    """Routes to the first registered parser able to handle the given mime type.

    Satisfies ``domain.ports.ParserRouter`` — the interface the application layer actually
    depends on.
    """

    def __init__(self, parsers: list[_FormatParser]) -> None:
        self._parsers = parsers

    def parse(self, *, mime_type: str, content: bytes) -> str:
        for parser in self._parsers:
            if parser.can_parse(mime_type):
                return parser.parse(content)
        raise UnsupportedMimeTypeError(f"No parser available for mime type '{mime_type}'.")


def default_parser_router() -> ParserRouter:
    return ParserRouter(
        [
            PlainTextParser(),
            MarkdownParser(),
            HtmlParser(),
            CsvParser(),
            DocxParser(),
            XlsxParser(),
            EmlParser(),
            ImageParser(TesseractOcrExtractor()),
            PyPdfParser(TesseractOcrExtractor()),
        ]
    )
