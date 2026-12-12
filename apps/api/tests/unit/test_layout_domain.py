"""Unit tests for Wave 7 layout domain + application logic — pure functions,
no I/O, no database."""

from __future__ import annotations

import pytest

from auditmind_api.ingestion.application.extraction import extract_invoice_fields
from auditmind_api.ingestion.application.layout import (
    attach_field_sources,
    compare_field_values,
    compare_readings,
    derive_review_items,
    locate_snippet,
    low_confidence_pages,
    route_layout_value,
)
from auditmind_api.ingestion.domain.entities import ExtractionRouting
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
    ReviewItemReason,
    VisionReading,
    VisionReadingStatus,
)

INVOICE_TEXT = (
    "MERIDIAN LOGISTICS INC.\n"
    "Invoice Number: INV-10456\n"
    "Invoice Date: October 12, 2026\n"
    "Total Due: $2,321.70\n"
)


def _bbox(page: int = 1) -> BoundingBox:
    return BoundingBox(page_number=page, x0=0.05, y0=0.03, x1=0.95, y1=0.12)


def _page(
    text: str = INVOICE_TEXT,
    *,
    page_number: int = 1,
    mean_confidence: float = 0.99,
    handwriting: HandwritingStatus = HandwritingStatus.UNSUPPORTED,
    blocks: tuple[LayoutBlock, ...] | None = None,
    tables: tuple[LayoutTable, ...] = (),
) -> LayoutPage:
    if blocks is None:
        lines = text.splitlines()
        offset = 0
        built: list[LayoutBlock] = []
        for line in lines:
            built.append(
                LayoutBlock(
                    kind="text",
                    text=line,
                    bbox=_bbox(page_number),
                    confidence=mean_confidence,
                    char_start=offset,
                    char_end=offset + len(line),
                )
            )
            offset += len(line) + 1
        blocks = tuple(built)
    return LayoutPage(
        page_number=page_number,
        source=LayoutSource.NATIVE_TEXT,
        text=text,
        blocks=blocks,
        tables=tables,
        mean_confidence=mean_confidence,
        handwriting=handwriting,
    )


def _parsed(
    pages: tuple[LayoutPage, ...] | None = None,
) -> ParsedDocument:
    pages = pages if pages is not None else (_page(),)
    return ParsedDocument(
        backend=ParserBackend.LOCAL,
        pages=pages,
        text="\n\n".join(page.text for page in pages),
        overall_confidence=sum(p.mean_confidence for p in pages) / len(pages),
        has_handwriting=any(p.handwriting is HandwritingStatus.CONFIRMED for p in pages),
    )


class TestBoundingBox:
    def test_rejects_inverted_box(self) -> None:
        with pytest.raises(ValueError, match="inverted or empty"):
            BoundingBox(page_number=1, x0=0.5, y0=0.1, x1=0.4, y1=0.2)

    def test_rejects_out_of_range_coordinate(self) -> None:
        with pytest.raises(ValueError, match="outside"):
            BoundingBox(page_number=1, x0=0.0, y0=0.0, x1=1.2, y1=0.5)

    def test_rejects_page_zero(self) -> None:
        with pytest.raises(ValueError, match="page_number"):
            BoundingBox(page_number=0, x0=0.0, y0=0.0, x1=1.0, y1=1.0)

    def test_round_trips_through_dict(self) -> None:
        box = _bbox()
        assert BoundingBox.from_dict(box.to_dict()) == box


class TestRouteLayoutValue:
    def test_high_confidence_auto_posts(self) -> None:
        routing, _ = route_layout_value(0.98)
        assert routing is ExtractionRouting.AUTO_POST

    def test_mid_confidence_reviews(self) -> None:
        routing, _ = route_layout_value(0.90)
        assert routing is ExtractionRouting.REVIEW

    def test_low_confidence_rejects(self) -> None:
        routing, _ = route_layout_value(0.50)
        assert routing is ExtractionRouting.REJECT

    def test_handwriting_never_auto_posts_regardless_of_score(self) -> None:
        # Even a 0.99 handwriting read is floored to review — handwriting
        # has no credible published audit-grade accuracy rate.
        routing, reasons = route_layout_value(0.99, is_handwriting=True)
        assert routing is ExtractionRouting.REVIEW
        assert any("handwriting" in r for r in reasons)

    def test_chart_estimate_never_auto_posts_regardless_of_score(self) -> None:
        routing, reasons = route_layout_value(0.99, is_chart_estimate=True)
        assert routing is ExtractionRouting.REVIEW
        assert any("estimate" in r for r in reasons)

    def test_handwriting_below_reject_stays_rejected(self) -> None:
        # The floor is a floor, not a promotion: a 0.50 handwriting read is
        # rejected (also human-handled), with the handwriting reason kept.
        routing, reasons = route_layout_value(0.50, is_handwriting=True)
        assert routing is ExtractionRouting.REJECT
        assert any("handwriting" in r for r in reasons)


class TestLowConfidencePages:
    def test_only_pages_below_threshold_are_listed(self) -> None:
        parsed = _parsed((_page(mean_confidence=0.99), _page(page_number=2, mean_confidence=0.60)))
        low = low_confidence_pages(parsed, threshold=0.80)
        assert [page.page_number for page in low] == [2]

    def test_threshold_is_exclusive(self) -> None:
        parsed = _parsed((_page(mean_confidence=0.80),))
        assert low_confidence_pages(parsed, threshold=0.80) == ()


class TestCompareReadings:
    def test_identical_texts_have_no_disagreements(self) -> None:
        assert compare_readings("Total $100.00", "Total $100.00", page_number=1) == ()

    def test_changed_line_is_one_disagreement_with_both_values(self) -> None:
        disagreements = compare_readings(
            "Total Due: $2,321.70\nDate: 12 Oct 2026",
            "Total Due: $2,321.17\nDate: 12 Oct 2026",
            page_number=2,
        )
        assert len(disagreements) == 1
        assert disagreements[0].field_or_region == "page 2, lines 1–1"
        assert "$2,321.70" in disagreements[0].first_value
        assert "$2,321.17" in disagreements[0].second_value
        assert "second reading, not ground truth" in disagreements[0].note

    def test_field_comparison_flags_missing_values(self) -> None:
        disagreements = compare_field_values(
            {"total": "$100.00", "vendor": "Acme"},
            {"total": "$100.00"},
        )
        assert len(disagreements) == 1
        assert disagreements[0].field_or_region == "vendor"
        assert disagreements[0].second_value == "(not read)"


class TestLocateSnippet:
    def test_locates_span_with_block_bbox(self) -> None:
        parsed = _parsed()
        snippet = locate_snippet(parsed, "Invoice Number: INV-10456")
        assert snippet is not None
        assert snippet.page_number == 1
        assert snippet.text == "Invoice Number: INV-10456"
        assert snippet.bbox == _bbox()

    def test_returns_none_when_span_is_absent(self) -> None:
        parsed = _parsed()
        assert locate_snippet(parsed, "No such value anywhere") is None

    def test_full_page_bbox_when_no_block_contains_the_span(self) -> None:
        page = LayoutPage(
            page_number=1,
            source=LayoutSource.NATIVE_TEXT,
            text=INVOICE_TEXT,
            blocks=(),
            mean_confidence=0.99,
        )
        snippet = locate_snippet(_parsed((page,)), "Invoice Number: INV-10456")
        assert snippet is not None
        assert snippet.bbox.x0 == 0.0 and snippet.bbox.x1 == 1.0


class TestAttachFieldSources:
    def test_every_extracted_field_gets_a_snippet(self) -> None:
        extraction = extract_invoice_fields(INVOICE_TEXT)
        sources = attach_field_sources(extraction, _parsed())
        assert sources["invoice_number"]["text"] == "Invoice Number: INV-10456"
        assert sources["invoice_number"]["page_number"] == 1
        assert sources["invoice_number"]["bbox"]["x0"] == pytest.approx(0.05)
        assert sources["total"]["text"] == "Total Due: $2,321.70"
        assert sources["vendor"]["routing"] == ExtractionRouting.REVIEW.value

    def test_chart_estimate_cell_flags_the_field(self) -> None:
        cell = LayoutCell(
            row=0,
            col=0,
            text="$2,321.70",
            bbox=_bbox(),
            confidence=0.88,
            is_chart_estimate=True,
        )
        table = LayoutTable(bbox=_bbox(), rows=((cell,),), confidence=0.88)
        page = _page(tables=(table,))
        extraction = extract_invoice_fields(INVOICE_TEXT)
        sources = attach_field_sources(extraction, _parsed((page,)))
        assert sources["total"]["is_chart_estimate"] is True
        assert sources["total"]["routing"] == ExtractionRouting.REVIEW.value


class TestDeriveReviewItems:
    def test_low_confidence_vendor_goes_to_review(self) -> None:
        extraction = extract_invoice_fields(INVOICE_TEXT)
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed(),
            extraction=extraction,
        )
        vendor_items = [i for i in items if i.field_name == "vendor"]
        assert len(vendor_items) == 1
        assert vendor_items[0].reason is ReviewItemReason.LOW_CONFIDENCE
        assert vendor_items[0].snippet is not None

    def test_handwriting_page_creates_a_page_item(self) -> None:
        page = _page(handwriting=HandwritingStatus.CONFIRMED)
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed((page,)),
            extraction=None,
        )
        assert len(items) == 1
        assert items[0].reason is ReviewItemReason.HANDWRITING
        assert items[0].item_kind == "page"

    def test_unsupported_handwriting_creates_no_item(self) -> None:
        # "Unsupported" means not checked — it must not invent a review
        # item for handwriting that was never detected.
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed(),
            extraction=None,
        )
        assert items == ()

    def test_chart_estimate_cell_creates_an_item(self) -> None:
        cell = LayoutCell(
            row=0,
            col=0,
            text="$1,000.00",
            bbox=_bbox(),
            confidence=0.95,
            is_chart_estimate=True,
        )
        table = LayoutTable(bbox=_bbox(), rows=((cell,),), confidence=0.95)
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed((_page(tables=(table,)),)),
            extraction=None,
        )
        assert len(items) == 1
        assert items[0].reason is ReviewItemReason.CHART_ESTIMATE

    def test_vision_disagreement_creates_an_item(self) -> None:
        reading = VisionReading(
            id="read-1",
            document_id="doc-1",
            engagement_id="eng-1",
            page_number=1,
            status=VisionReadingStatus.DISAGREEMENT,
            model_alias="audit-long-doc",
            llm_used=True,
            first_text="Total $100.00",
            second_text="Total $101.00",
            disagreements=compare_readings("Total $100.00", "Total $101.00", page_number=1),
        )
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed(),
            extraction=None,
            readings=(reading,),
        )
        assert len(items) == 1
        assert items[0].reason is ReviewItemReason.VISION_DISAGREEMENT

    def test_items_are_deduplicated(self) -> None:
        page = _page(handwriting=HandwritingStatus.CONFIRMED)
        reading = VisionReading(
            id="read-1",
            document_id="doc-1",
            engagement_id="eng-1",
            page_number=1,
            status=VisionReadingStatus.DISAGREEMENT,
            model_alias="audit-long-doc",
            llm_used=True,
            disagreements=compare_readings("A", "B", page_number=1),
        )
        items = derive_review_items(
            document_id="doc-1",
            engagement_id="eng-1",
            parsed=_parsed((page,)),
            extraction=None,
            readings=(reading, reading),
        )
        reasons = [i.reason for i in items]
        assert reasons.count(ReviewItemReason.VISION_DISAGREEMENT) == 1
        assert reasons.count(ReviewItemReason.HANDWRITING) == 1
