"""Wave A unit tests — format registry, new parsers, image processing,
and image layout parsing. No database, no tesseract binary: OCR is faked
where the real binary would be needed (this environment has none)."""

from __future__ import annotations

import io
import zipfile

import pytest
from PIL import Image

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    OcrUnavailableError,
    UnsupportedMimeTypeError,
)
from auditmind_api.ingestion.application.formats import (
    SUPPORTED_MIME_TYPES,
    is_image_mime_type,
    resolve_mime_type,
)
from auditmind_api.ingestion.domain.layout import BoundingBox, ParserBackend
from auditmind_api.ingestion.infrastructure.image_processing import (
    PillowImageInspector,
    make_preview,
    make_thumbnail,
    normalise_image,
    probe_image,
)
from auditmind_api.ingestion.infrastructure.layout_parsers import (
    LocalLayoutParser,
    _Word,
)
from auditmind_api.ingestion.infrastructure.parsers import (
    CsvParser,
    DocxParser,
    EmlParser,
    HtmlParser,
    ImageParser,
    MarkdownParser,
    XlsxParser,
    default_parser_router,
)


def _png_bytes(*, width: int = 200, height: int = 100) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _docx_bytes(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


class _FakeOcr:
    def __init__(self, text: str = "Invoice INV-10456 total 2321.70") -> None:
        self.text = text

    def extract_text(self, image_png: bytes) -> str:
        return self.text


# --- formats ---------------------------------------------------------------


def test_supported_mime_types_cover_wave_a_formats() -> None:
    for mime_type in (
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/tiff",
        "image/bmp",
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/csv",
        "text/markdown",
        "text/html",
        "message/rfc822",
        "application/zip",
    ):
        assert mime_type in SUPPORTED_MIME_TYPES
    assert is_image_mime_type("image/png")
    assert not is_image_mime_type("application/pdf")


def test_resolve_mime_type_falls_back_to_extension() -> None:
    assert (
        resolve_mime_type(filename="scan.png", content_type="application/octet-stream")
        == "image/png"
    )
    assert (
        resolve_mime_type(filename="invoice.docx", content_type=None)
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert resolve_mime_type(filename="notes.txt", content_type="text/plain") == "text/plain"
    # Unknown extension + unknown type: the declared type survives, so the
    # failure downstream names the real type.
    assert (
        resolve_mime_type(filename="blob.xyz", content_type="application/x-xyz")
        == "application/x-xyz"
    )


# --- parsers ---------------------------------------------------------------


def test_docx_parser_reads_paragraphs_in_order() -> None:
    text = DocxParser().parse(_docx_bytes(["Invoice INV-1", "Total $100"]))
    assert text == "Invoice INV-1\nTotal $100"


def test_docx_parser_fails_loudly_on_non_docx_bytes() -> None:
    with pytest.raises(DocumentParsingError):
        DocxParser().parse(b"not a zip file")


def test_xlsx_parser_reads_sheets_as_text() -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet["A1"] = "Vendor"
    sheet["B1"] = 123
    buffer = io.BytesIO()
    workbook.save(buffer)
    text = XlsxParser().parse(buffer.getvalue())
    assert "Vendor | 123" in text
    assert "[Sheet: Sheet]" in text


def test_csv_parser_joins_cells_and_rejects_empty() -> None:
    assert CsvParser().parse(b"a,b\n1,2\n") == "a | b\n1 | 2"
    with pytest.raises(DocumentParsingError):
        CsvParser().parse(b"")


def test_markdown_and_html_parsers() -> None:
    assert MarkdownParser().parse(b"# Title\nbody") == "# Title\nbody"
    assert HtmlParser().parse(b"<p>Hello <b>world</b></p>") == "Hello\nworld"
    with pytest.raises(DocumentParsingError):
        HtmlParser().parse(b"<p>   </p>")


def test_eml_parser_reads_headers_and_body() -> None:
    raw = b"From: a@example.com\nSubject: Invoice\n\nPlease find the invoice attached."
    text = EmlParser().parse(raw)
    assert "Subject: Invoice" in text
    assert "Please find the invoice attached." in text


def test_image_parser_uses_ocr_and_fails_loudly_without_it() -> None:
    assert "INV-10456" in ImageParser(_FakeOcr()).parse(_png_bytes())
    with pytest.raises(OcrUnavailableError):
        ImageParser(None).parse(_png_bytes())
    with pytest.raises(DocumentParsingError):
        ImageParser(_FakeOcr(text="   ")).parse(_png_bytes())


def test_default_router_rejects_unsupported_types_loudly() -> None:
    with pytest.raises(UnsupportedMimeTypeError):
        default_parser_router().parse(mime_type="application/x-executable", content=b"MZ")


# --- image processing ------------------------------------------------------


def test_probe_image_reports_dimensions_and_format() -> None:
    width, height, image_format, exif = probe_image(_png_bytes(width=200, height=100))
    assert (width, height) == (200, 100)
    assert image_format == "PNG"
    assert exif == {}


def test_probe_image_fails_loudly_on_non_image_bytes() -> None:
    with pytest.raises(DocumentParsingError):
        probe_image(b"not an image")


def test_normalise_and_derivatives_keep_png_and_shrink() -> None:
    png_bytes, deskew_applied, _exif = normalise_image(_png_bytes(width=800, height=400))
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert deskew_applied is False
    thumbnail = make_thumbnail(png_bytes)
    preview = make_preview(png_bytes)
    with Image.open(io.BytesIO(thumbnail)) as image:
        assert max(image.size) <= 320
    with Image.open(io.BytesIO(preview)) as image:
        assert max(image.size) <= 1280
    inspector = PillowImageInspector()
    assert inspector.probe(_png_bytes())[0] == 200
    assert inspector.thumbnail_png(png_bytes) == thumbnail


# --- image layout ----------------------------------------------------------


class _FakeWordOcr:
    """Word-level OCR stub: two words on one line, known boxes."""

    def extract_words(self, image_png: bytes, *, page_number: int):
        words = [
            _Word(
                text="Invoice",
                bbox=BoundingBox(page_number=page_number, x0=0.1, y0=0.1, x1=0.3, y1=0.2),
                confidence=0.9,
                x0_pt=10.0,
                x1_pt=30.0,
                baseline_pt=80.0,
                font_size=10.0,
            ),
            _Word(
                text="INV-10456",
                bbox=BoundingBox(page_number=page_number, x0=0.4, y0=0.1, x1=0.7, y1=0.2),
                confidence=0.85,
                x0_pt=40.0,
                x1_pt=70.0,
                baseline_pt=80.0,
                font_size=10.0,
            ),
        ]
        return words, 100, 100


def test_local_layout_parser_reads_images_with_bboxes() -> None:
    parser = LocalLayoutParser(ocr=_FakeWordOcr())  # type: ignore[arg-type]
    parsed = parser.parse_layout(mime_type="image/png", content=_png_bytes())
    assert parsed.backend is ParserBackend.LOCAL
    assert len(parsed.pages) == 1
    assert "INV-10456" in parsed.text
    assert parsed.pages[0].mean_confidence == pytest.approx(0.875)
    block = parsed.pages[0].blocks[0]
    assert block.bbox.x0 == pytest.approx(0.1)
    assert block.bbox.x1 == pytest.approx(0.7)
    assert parser.render_page_image(content=_png_bytes(), page_number=1) is not None


def test_local_layout_parser_rejects_unsupported_layout_types() -> None:
    parser = LocalLayoutParser(ocr=_FakeWordOcr())  # type: ignore[arg-type]
    with pytest.raises(UnsupportedMimeTypeError):
        parser.parse_layout(
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            content=b"bytes",
        )
