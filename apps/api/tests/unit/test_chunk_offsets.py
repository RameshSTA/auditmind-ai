"""Unit tests for audit-unit chunk annotation (Wave 2, item 1) — every chunk
records its audit unit (invoice / contract clause / statement line / general),
its reference, and its page/line span in the source document."""

from __future__ import annotations

from auditmind_api.ingestion.application.chunking import annotate_chunks, chunk_text


def test_invoice_chunk_records_unit_ref_and_lines() -> None:
    text = (
        "Vendor master agreement\n\n"
        "Invoice INV-10456 from Meridian Logistics for $2,321.70, "
        "shipped 2026-02-09 and paid in full."
    )
    annotated = annotate_chunks(text, chunk_text(text))
    invoice_chunks = [c for c in annotated if c.unit_type == "invoice"]
    assert invoice_chunks, "no chunk was recognised as an invoice unit"
    chunk = invoice_chunks[0]
    assert chunk.unit_ref == "INV-10456"
    assert chunk.page_number == 1
    assert chunk.line_start is not None and chunk.line_end is not None
    assert chunk.line_start <= chunk.line_end


def test_contract_clause_chunk_records_clause_ref() -> None:
    text = (
        "Clause 4.2 Duplicate payments\n\n"
        "Any payment duplicated within 30 days must be reported."
    )
    annotated = annotate_chunks(text, chunk_text(text))
    assert any(
        c.unit_type == "contract_clause" and c.unit_ref is not None and "4.2" in c.unit_ref
        for c in annotated
    )


def test_statement_line_chunk_records_statement_line_unit() -> None:
    text = (
        "2026-02-09 Meridian Logistics freight $2,321.70\n\n"
        "2026-02-12 Meridian Logistics freight $2,321.70"
    )
    annotated = annotate_chunks(text, chunk_text(text))
    assert any(c.unit_type == "statement_line" for c in annotated)


def test_general_prose_stays_general_with_page_and_lines() -> None:
    text = "This memo summarises the quarter.\n\nNothing here names an invoice or a clause."
    annotated = annotate_chunks(text, chunk_text(text))
    assert all(c.unit_type == "general" for c in annotated)
    assert all(c.page_number == 1 for c in annotated)
    assert annotated[0].line_start == 1


def test_form_feed_advances_the_page_number() -> None:
    # The first paragraph is over the chunk budget on its own, so it flushes as
    # its own chunk; the invoice paragraph lands on page 2 after the form feed.
    first_page = " ".join(["filler"] * 400)
    second_page = "Second page text mentioning INV-10461 for $2,321.70. " + " ".join(
        ["detail"] * 60
    )
    text = f"{first_page}\n\n\f{second_page}"
    annotated = annotate_chunks(text, chunk_text(text))
    pages = {c.page_number for c in annotated}
    assert pages == {1, 2}
    second_page = [c for c in annotated if c.page_number == 2]
    assert second_page and second_page[0].unit_type == "invoice"
