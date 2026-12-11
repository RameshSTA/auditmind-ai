"""Structure-aware chunking.

Paragraphs (blank-line-separated blocks) are the primary split boundary and are never split
unless a single paragraph alone exceeds the word budget, in which case it is further split with
overlap. A trailing fragment below the minimum floor is merged into its predecessor rather than
indexed alone.

Chunk size is budgeted in **words**, not tokens: no embedding model's real tokenizer is available
in this environment, and word count is a standard, honestly-labeled approximation (roughly 0.75
tokens per word for English text) rather than a claim of token-exact sizing. A real tokenizer-based
budget could replace this without changing the paragraph-boundary logic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_TARGET_WORDS = 375  # approximates ~500 tokens at ~0.75 tokens/word
DEFAULT_MIN_WORDS = 40  # approximates ~50 tokens
DEFAULT_OVERLAP_RATIO = 0.12


@dataclass(frozen=True)
class TextChunk:
    text: str
    char_start: int
    char_end: int
    # Audit-unit provenance (Wave 2, item 1) — populated by ``annotate_chunks``,
    # not by the splitter itself: which audit unit this chunk belongs to
    # (``invoice`` / ``contract_clause`` / ``statement_line`` / ``general``),
    # the unit's reference (e.g. ``INV-10456``), and the page/line span of the
    # chunk in the source document. ``page_number`` counts ``\f`` form feeds
    # (PDF page breaks) from the document start, 1-based; ``line_start`` /
    # ``line_end`` are 1-based line numbers in the extracted text.
    unit_type: str = "general"
    unit_ref: str | None = None
    page_number: int | None = None
    line_start: int | None = None
    line_end: int | None = None


_INVOICE_RE = re.compile(r"\bINV[- ]?\d{4,}\b", re.IGNORECASE)
_CLAUSE_RE = re.compile(r"\b(?:clause|section|article)\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_STATEMENT_LINE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b.*\$?\s?\d[\d,]*\.\d{2}\b")


def _detect_unit(text: str) -> tuple[str, str | None]:
    """The audit unit a piece of text belongs to: an invoice reference wins
    (one invoice = one audit unit), then a contract clause, then a dated
    statement line carrying an amount, then ``general`` prose."""
    invoice = _INVOICE_RE.search(text)
    if invoice:
        return "invoice", invoice.group(0).upper().replace(" ", "")
    clause = _CLAUSE_RE.search(text)
    if clause:
        return "contract_clause", clause.group(0)
    if _STATEMENT_LINE_RE.search(text):
        return "statement_line", None
    return "general", None


def annotate_chunks(text: str, chunks: Sequence[TextChunk]) -> list[TextChunk]:
    """Annotates already-split chunks with audit-unit provenance, computed from
    the chunk's character offsets in the full extracted text — the splitter's
    offsets are exact for whole paragraphs (see module docstring), so the
    derived page/line numbers are exact too. A chunk spanning two units takes
    the unit of its first line (the unit it opens in); the page is the count
    of form feeds before the chunk start, +1."""
    annotated: list[TextChunk] = []
    for chunk in chunks:
        # A form feed is a page break: a chunk starting *at* the feed starts on
        # the new page, so the feed at the chunk's own start counts as well.
        page_number = text.count("\f", 0, chunk.char_start) + 1
        if text[chunk.char_start : chunk.char_start + 1] == "\f":
            page_number += 1
        line_start = text.count("\n", 0, chunk.char_start) + 1
        line_end = text.count("\n", 0, chunk.char_end) + 1
        unit_type, unit_ref = _detect_unit(chunk.text)
        annotated.append(
            TextChunk(
                text=chunk.text,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                unit_type=unit_type,
                unit_ref=unit_ref,
                page_number=page_number,
                line_start=line_start,
                line_end=line_end,
            )
        )
    return annotated


def chunk_text(
    text: str,
    *,
    target_words: int = DEFAULT_TARGET_WORDS,
    min_words: int = DEFAULT_MIN_WORDS,
    overlap_ratio: float = DEFAULT_OVERLAP_RATIO,
) -> list[TextChunk]:
    """Splits ``text`` into structure-aware chunks. See module docstring for the policy."""
    paragraphs = _split_paragraphs(text)
    chunks: list[TextChunk] = []
    buffer: list[tuple[str, int, int]] = []
    buffer_words = 0

    def flush() -> None:
        nonlocal buffer, buffer_words
        if not buffer:
            return
        start = buffer[0][1]
        end = buffer[-1][2]
        combined = "\n\n".join(p[0] for p in buffer)
        chunks.append(TextChunk(text=combined, char_start=start, char_end=end))
        buffer = []
        buffer_words = 0

    for para_text, para_start, para_end in paragraphs:
        para_word_count = len(para_text.split())

        if para_word_count > target_words:
            flush()
            chunks.extend(
                _split_large_paragraph(para_text, para_start, target_words, overlap_ratio)
            )
            continue

        if buffer_words + para_word_count > target_words and buffer_words >= min_words:
            flush()

        buffer.append((para_text, para_start, para_end))
        buffer_words += para_word_count

    flush()

    if len(chunks) >= 2 and len(chunks[-1].text.split()) < min_words:
        last = chunks.pop()
        prev = chunks.pop()
        chunks.append(
            TextChunk(
                text=f"{prev.text}\n\n{last.text}",
                char_start=prev.char_start,
                char_end=last.char_end,
            )
        )

    return chunks


def _split_paragraphs(text: str) -> list[tuple[str, int, int]]:
    """Returns ``(paragraph_text, char_start, char_end)`` triples, splitting on blank lines."""
    paragraphs: list[tuple[str, int, int]] = []
    cursor = 0
    for block in text.split("\n\n"):
        start = text.index(block, cursor) if block else cursor
        end = start + len(block)
        stripped = block.strip()
        if stripped:
            paragraphs.append((stripped, start, end))
        cursor = end
    return paragraphs


def _split_large_paragraph(
    para_text: str, para_start: int, target_words: int, overlap_ratio: float
) -> list[TextChunk]:
    """A single paragraph too large to fit in one chunk: split by word count with overlap.

    Character offsets for these sub-chunks are approximate (anchored to the parent paragraph's
    start, not re-scanned per sub-chunk) — an accepted, documented approximation for the rare
    oversized-paragraph case; whole untouched paragraphs (the common case, handled above) retain
    exact offsets.
    """
    words = para_text.split()
    overlap_words = max(1, round(target_words * overlap_ratio))
    step = max(1, target_words - overlap_words)

    sub_chunks: list[TextChunk] = []
    i = 0
    while i < len(words):
        window = words[i : i + target_words]
        sub_text = " ".join(window)
        sub_chunks.append(
            TextChunk(text=sub_text, char_start=para_start, char_end=para_start + len(sub_text))
        )
        if i + target_words >= len(words):
            break
        i += step

    return sub_chunks
