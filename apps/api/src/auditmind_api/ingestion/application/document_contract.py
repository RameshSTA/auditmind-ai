"""Document contract — schema validation for an extracted document, before chunking.

Runs over the text a parser extracted, *before* any chunk is persisted, so a document
that carries no usable content fails loudly with a structured report instead of
silently producing zero chunks (or one empty chunk) and looking "parsed" downstream.
The mirror image of ``risk.application.data_quality.check_transaction_records``,
which does the same job for transaction batches: validate the input at the boundary,
fail atomically, keep the report.

The contract is deliberately small — it checks what can be checked without a model,
a database, or the original file:

- **empty text** — the parser returned nothing at all (blank/scanned file, parser
  that swallowed the content). A contract failure.
- **whitespace-only text** — same, but the parser returned only spaces/newlines.
- **text length bound** — extracted text longer than ``max_text_chars`` is rejected
  rather than chunked into an unbounded number of rows. The default (1,000,000
  characters, roughly a thousand-page document) is a safety bound, not a statement
  about normal documents; callers ingesting genuinely larger corpora pass a larger
  bound explicitly.
- **chunk count bound** — the text, once chunked with the real ``chunk_text``
  (same function the service uses), must not exceed ``max_chunks`` chunks. The
  chunk count is computed with the real chunker, not estimated from word count,
  so the bound is enforced against exactly what would be persisted.

What this does *not* do: it does not judge whether the text is *meaningful* (a page
of repeated filler passes — semantic quality is the retrieval/eval layer's job), it
does not check the file's MIME type (the parser router owns that), and it does not
deduplicate (``IngestionService`` already does that, earlier, by content hash).
"""

from __future__ import annotations

from dataclasses import dataclass

from auditmind_api.ingestion.application.chunking import TextChunk, chunk_text

DEFAULT_MAX_TEXT_CHARS = 1_000_000
DEFAULT_MAX_CHUNKS = 2_000


@dataclass(frozen=True)
class ContractViolation:
    """One failed clause of the document contract."""

    field: str
    code: str
    message: str


@dataclass(frozen=True)
class DocumentContractReport:
    """The outcome of validating one extracted document.

    ``passed`` is True only when there are no violations. ``chunk_count`` is the
    number of chunks the real chunker would produce (0 when the text failed before
    chunking was attempted — an empty document has nothing to chunk). ``chunks`` is
    the chunker's actual output for the text (empty when the text failed before
    chunking, or when it failed the length bound): a caller that has already
    validated the text reuses these chunks instead of chunking the document a
    second time — ``IngestionService`` does exactly that.
    """

    text_length_chars: int
    chunk_count: int
    violations: tuple[ContractViolation, ...] = ()
    chunks: tuple[TextChunk, ...] = ()

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0

    def summary(self) -> str:
        if self.passed:
            return (
                f"Document contract passed: {self.text_length_chars} chars, "
                f"{self.chunk_count} chunk(s)."
            )
        joined = "; ".join(v.message for v in self.violations)
        return f"Document contract failed: {joined}"


def validate_document_text(
    text: str,
    *,
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
) -> DocumentContractReport:
    """Validates extracted document text against the document contract.

    Bounds are keyword-only parameters (with the module defaults) so tests can
    exercise the oversized / too-many-chunks paths with small bounds instead of
    constructing megabyte fixtures, and so a caller with a legitimately larger
    corpus can raise the bound explicitly rather than silently bypassing the check.
    """
    if max_text_chars <= 0:
        raise ValueError("max_text_chars must be positive")
    if max_chunks <= 0:
        raise ValueError("max_chunks must be positive")

    if not text:
        return DocumentContractReport(
            text_length_chars=0,
            chunk_count=0,
            violations=(
                ContractViolation(
                    field="text",
                    code="empty_text",
                    message="Extracted text is empty: the document produced no content to index.",
                ),
            ),
        )
    if not text.strip():
        return DocumentContractReport(
            text_length_chars=len(text),
            chunk_count=0,
            violations=(
                ContractViolation(
                    field="text",
                    code="whitespace_only_text",
                    message=(
                        "Extracted text is whitespace-only: the document produced no "
                        "content to index."
                    ),
                ),
            ),
        )
    if len(text) > max_text_chars:
        return DocumentContractReport(
            text_length_chars=len(text),
            chunk_count=0,
            violations=(
                ContractViolation(
                    field="text",
                    code="text_too_long",
                    message=(
                        f"Extracted text is {len(text)} characters, exceeding the "
                        f"maximum of {max_text_chars}."
                    ),
                ),
            ),
        )

    chunks = chunk_text(text)
    if len(chunks) > max_chunks:
        return DocumentContractReport(
            text_length_chars=len(text),
            chunk_count=len(chunks),
            violations=(
                ContractViolation(
                    field="chunks",
                    code="too_many_chunks",
                    message=(
                        f"Extracted text would produce {len(chunks)} chunks, exceeding "
                        f"the maximum of {max_chunks}."
                    ),
                ),
            ),
            chunks=tuple(chunks),
        )

    return DocumentContractReport(
        text_length_chars=len(text),
        chunk_count=len(chunks),
        violations=(),
        chunks=tuple(chunks),
    )
