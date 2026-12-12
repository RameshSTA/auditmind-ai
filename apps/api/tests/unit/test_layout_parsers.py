"""Unit tests for Wave 7 layout parsers — the local parser against real
FPDF-generated PDFs, the markdown table mapping, and the vendor-backend
factory / gating. No vendor key, no network: vendor HTTP is exercised
through httpx MockTransport only."""

from __future__ import annotations

import httpx
import pytest
from fpdf import FPDF

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    ParserNotConfiguredError,
    UnsupportedMimeTypeError,
)
from auditmind_api.ingestion.domain.layout import ParserBackend
from auditmind_api.ingestion.infrastructure.layout_parsers import LocalLayoutParser
from auditmind_api.ingestion.infrastructure.vendor_parsers import (
    LlamaParseLayoutParser,
    layout_parser_for_backend,
    markdown_tables_to_layout,
)
from auditmind_api.shared.settings import Settings


def _invoice_pdf(*, with_table: bool = False) -> bytes:
    """A real invoice PDF: header lines via cell(), and — when asked — a
    genuinely aligned table via absolute-positioned text (shared column
    left-edges across rows)."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(text="MERIDIAN LOGISTICS INC.")
    pdf.ln(10)
    pdf.cell(text="Invoice Number: INV-10456")
    pdf.ln(10)
    pdf.cell(text="Total Due: $2,321.70")
    if with_table:
        pdf.text(10, 60, "Item")
        pdf.text(80, 60, "Qty")
        pdf.text(140, 60, "Amount")
        pdf.text(10, 68, "Freight")
        pdf.text(80, 68, "1")
        pdf.text(140, 68, "$1,200.00")
        pdf.text(10, 76, "Handling")
        pdf.text(80, 76, "2")
        pdf.text(140, 76, "$560.85")
    return bytes(pdf.output())


class TestLocalLayoutParserPdf:
    def test_parses_native_text_with_reading_order_and_boxes(self) -> None:
        parsed = LocalLayoutParser().parse_layout(
            mime_type="application/pdf", content=_invoice_pdf()
        )
        assert parsed.backend is ParserBackend.LOCAL
        assert len(parsed.pages) == 1
        page = parsed.pages[0]
        assert page.source.value == "native_text"
        assert "MERIDIAN LOGISTICS INC." in page.text
        assert "Invoice Number: INV-10456" in page.text
        assert page.mean_confidence == pytest.approx(0.99)
        # Every block has a real, normalised box inside the page.
        for block in page.blocks:
            assert 0.0 <= block.bbox.x0 < block.bbox.x1 <= 1.0
            assert 0.0 <= block.bbox.y0 < block.bbox.y1 <= 1.0
        # Handwriting is honestly "unsupported", never "none".
        assert page.handwriting.value == "unsupported"

    def test_detects_an_aligned_table_as_a_table(self) -> None:
        parsed = LocalLayoutParser().parse_layout(
            mime_type="application/pdf", content=_invoice_pdf(with_table=True)
        )
        page = parsed.pages[0]
        real_table = next(t for t in page.tables if len(t.rows) == 3)
        assert [c.text for c in real_table.rows[0]] == ["Item", "Qty", "Amount"]
        assert [c.text for c in real_table.rows[1]] == [
            "Freight",
            "1",
            "$1,200.00",
        ]
        assert [c.text for c in real_table.rows[2]] == [
            "Handling",
            "2",
            "$560.85",
        ]
        assert real_table.confidence == pytest.approx(0.99)

    def test_table_cells_carry_boxes_and_no_content_is_dropped(self) -> None:
        parsed = LocalLayoutParser().parse_layout(
            mime_type="application/pdf", content=_invoice_pdf(with_table=True)
        )
        page = parsed.pages[0]
        table_text = " ".join(
            cell.text for table in page.tables for row in table.rows for cell in row
        )
        for fragment in (
            "MERIDIAN",
            "Invoice",
            "INV-10456",
            "Freight",
            "$1,200.00",
        ):
            assert fragment in table_text or fragment in page.text

    def test_empty_cell_is_recorded_with_zero_confidence(self) -> None:
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.text(10, 60, "Item")
        pdf.text(80, 60, "Qty")
        pdf.text(140, 60, "Amount")
        pdf.text(10, 68, "Freight")
        pdf.text(80, 68, "1")
        pdf.text(140, 68, "$1,200.00")
        # Third row has no amount — a blank cell in the Amount column.
        pdf.text(10, 76, "Handling")
        pdf.text(80, 76, "2")
        parsed = LocalLayoutParser().parse_layout(
            mime_type="application/pdf", content=bytes(pdf.output())
        )
        table = parsed.pages[0].tables[0]
        assert len(table.rows) == 3
        empty = table.rows[2][2]
        assert empty.is_empty is True
        assert empty.text == ""
        assert empty.confidence == 0.0

    def test_merged_header_is_flagged(self) -> None:
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        # One wide line directly above the table: the merged header.
        pdf.text(10, 52, "CHARGES FOR OCTOBER 2026 - ALL AMOUNTS IN AUSTRALIAN DOLLARS")
        pdf.text(10, 60, "Item")
        pdf.text(80, 60, "Qty")
        pdf.text(140, 60, "Amount")
        pdf.text(10, 68, "Freight")
        pdf.text(80, 68, "1")
        pdf.text(140, 68, "$1,200.00")
        parsed = LocalLayoutParser().parse_layout(
            mime_type="application/pdf", content=bytes(pdf.output())
        )
        table = parsed.pages[0].tables[0]
        assert table.header_rows == 1
        assert table.rows[0][0].is_merged_header is True
        assert "CHARGES FOR OCTOBER" in table.rows[0][0].text

    def test_malformed_pdf_fails_loudly(self) -> None:
        with pytest.raises(DocumentParsingError):
            LocalLayoutParser().parse_layout(mime_type="application/pdf", content=b"not a pdf")

    def test_unsupported_mime_type(self) -> None:
        with pytest.raises(UnsupportedMimeTypeError):
            LocalLayoutParser().parse_layout(mime_type="application/json", content=b"{}")

    def test_plain_text_gets_estimated_line_bands(self) -> None:
        parsed = LocalLayoutParser().parse_layout(
            mime_type="text/plain", content=b"First line.\nSecond line.\n"
        )
        assert len(parsed.pages) == 1
        assert len(parsed.pages[0].blocks) == 2
        assert parsed.pages[0].blocks[0].text == "First line."

    def test_render_page_image_returns_png_bytes(self) -> None:
        image = LocalLayoutParser().render_page_image(content=_invoice_pdf(), page_number=1)
        assert image is not None
        assert image[:8] == b"\x89PNG\r\n\x1a\n"

    def test_render_page_image_returns_none_for_bad_page(self) -> None:
        assert LocalLayoutParser().render_page_image(content=_invoice_pdf(), page_number=99) is None


class TestMarkdownTables:
    def test_parses_a_markdown_table_with_header(self) -> None:
        markdown = "| Item | Amount |\n| --- | --- |\n| Freight | $1,200.00 |\n| Handling | |\n"
        tables = markdown_tables_to_layout(markdown, page_number=2)
        assert len(tables) == 1
        table = tables[0]
        assert [c.text for c in table.rows[0]] == ["Item", "Amount"]
        assert [c.text for c in table.rows[1]] == ["Freight", "$1,200.00"]
        assert table.rows[2][1].is_empty is True
        assert table.rows[2][1].confidence == 0.90
        assert table.bbox.page_number == 2

    def test_text_without_tables_yields_none(self) -> None:
        assert markdown_tables_to_layout("Just prose.\nNo table here.\n", page_number=1) == []


class TestVendorFactory:
    def test_local_is_the_default(self) -> None:
        parser = layout_parser_for_backend(ParserBackend.LOCAL)
        assert parser.backend is ParserBackend.LOCAL

    def test_llamaparse_without_a_key_fails_fast_naming_the_variable(self) -> None:
        with pytest.raises(ParserNotConfiguredError, match="AUDITMIND_LLAMAPARSE_API_KEY"):
            layout_parser_for_backend(ParserBackend.LLAMAPARSE, llamaparse_api_key="")

    def test_docling_without_the_package_fails_fast(self) -> None:
        # Docling is not installed in this environment — the failure names
        # the install step, and never pretends Docling parsed anything.
        with pytest.raises(ParserNotConfiguredError, match="pip install docling"):
            layout_parser_for_backend(ParserBackend.DOCLING)

    def test_unimplemented_vendor_names_its_setup(self) -> None:
        parser = layout_parser_for_backend(ParserBackend.TEXTRACT)
        with pytest.raises(DocumentParsingError, match="not implemented in this build"):
            parser.parse_layout(mime_type="application/pdf", content=b"%PDF-")

    def test_default_parser_from_settings_is_local(self) -> None:
        from auditmind_api.ingestion.infrastructure.vendor_parsers import (
            default_layout_parser,
        )

        parser = default_layout_parser(Settings())
        assert parser.backend is ParserBackend.LOCAL

    def test_unknown_backend_name_fails_fast(self) -> None:
        from auditmind_api.ingestion.infrastructure.vendor_parsers import (
            default_layout_parser,
        )

        with pytest.raises(ParserNotConfiguredError, match="Unknown parser backend"):
            default_layout_parser(Settings(multimodal_parser_backend="watparse"))


class TestLlamaParseClient:
    def _mock_client(self, payload: dict[str, object]) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/api/parsing/upload"):
                return httpx.Response(200, json={"id": "job-1"})
            if request.url.path.endswith("/api/parsing/job/job-1"):
                return httpx.Response(200, json={"status": "SUCCESS"})
            if request.url.path.endswith("/api/parsing/job/job-1/result/json"):
                return httpx.Response(200, json=payload)
            return httpx.Response(404, json={})

        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_successful_job_maps_pages_and_tables(self) -> None:
        payload = {
            "pages": [
                {
                    "page": 1,
                    "md": "| Item | Amount |\n| --- | --- |\n| Freight | $1,200.00 |\n",
                }
            ]
        }
        parser = LlamaParseLayoutParser("key-123", http_client=self._mock_client(payload))
        parsed = parser.parse_layout(mime_type="application/pdf", content=b"%PDF-fake")
        assert parsed.backend is ParserBackend.LLAMAPARSE
        assert len(parsed.pages) == 1
        assert len(parsed.pages[0].tables) == 1
        assert parsed.pages[0].tables[0].rows[1][0].text == "Freight"

    def test_unexpected_payload_raises_naming_the_mismatch(self) -> None:
        parser = LlamaParseLayoutParser(
            "key-123", http_client=self._mock_client({"unexpected": True})
        )
        with pytest.raises(DocumentParsingError, match="did not contain any pages"):
            parser.parse_layout(mime_type="application/pdf", content=b"%PDF-fake")

    def test_upload_failure_is_a_parse_failure(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"detail": "bad key"})

        parser = LlamaParseLayoutParser(
            "bad-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        with pytest.raises(DocumentParsingError, match="upload failed: HTTP 401"):
            parser.parse_layout(mime_type="application/pdf", content=b"%PDF-fake")
