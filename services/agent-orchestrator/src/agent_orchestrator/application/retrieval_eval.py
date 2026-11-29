"""Retrieval eval harness — deterministic citation checks over fixed fixtures.

Scores an agent/Copilot answer against the passages it claims to cite, with no model
call: a citation is only as good as the passage it points at, and this module checks
exactly that, in the same ``[chunk:<id>]`` citation format the retrieval node writes
into its prompts (``application/nodes.py``).

What it checks:

- **Resolution** — every ``[chunk:<id>]`` marker in the answer names a chunk id that
  was actually supplied as a passage. A marker naming anything else is a fabricated
  citation: the answer claims evidence that was never retrieved.
- **Coverage** — what fraction of the answer's sentences carry at least one citation.
  An answer can resolve every citation it has and still be mostly uncited assertion;
  coverage catches that.
- **Use** — which supplied passages were never cited at all (retrieved but unused
  evidence — useful when tuning retrieval, not a failure on its own).

What it deliberately does *not* check: whether a cited sentence actually follows from
the cited passage's text (semantic faithfulness). That needs either word-overlap
heuristics that false-positive on paraphrase or a judge model call — both out of scope
for a deterministic harness. ``passed`` therefore means "citation hygiene is sound",
not "every claim is true"; the LLM-as-judge evaluator (``application/nodes.py``,
``evaluation``) remains the semantic check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_orchestrator.domain.entities import RetrievedChunk

_CITATION_RE = re.compile(r"\[chunk:([^\]\s]+)\]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class CitationEvaluation:
    """The result of checking one answer against its claimed evidence."""

    total_sentences: int
    cited_sentences: int
    coverage: float
    cited_chunk_ids: tuple[str, ...]
    unknown_citations: tuple[str, ...]
    unused_chunk_ids: tuple[str, ...]
    passed: bool

    @property
    def all_citations_resolve(self) -> bool:
        return len(self.unknown_citations) == 0


def _sentences(answer: str) -> list[str]:
    stripped = answer.strip()
    if not stripped:
        return []
    return [s for s in _SENTENCE_SPLIT_RE.split(stripped) if s.strip()]


def evaluate_citations(
    answer: str,
    passages: list[RetrievedChunk] | tuple[RetrievedChunk, ...],
    *,
    minimum_coverage: float = 0.5,
) -> CitationEvaluation:
    """Checks an answer's ``[chunk:<id>]`` citations against supplied passages.

    ``minimum_coverage`` is the fraction of sentences that must carry a citation for
    the answer to pass (default 0.5 — at least half the answer is cited). An empty
    answer has no sentences, so it can never pass; an answer with no citations at all
    fails on coverage even when there is nothing unresolvable in it.
    """
    if not 0.0 <= minimum_coverage <= 1.0:
        raise ValueError("minimum_coverage must be between 0.0 and 1.0")

    passage_ids = [chunk.chunk_id for chunk in passages]
    passage_id_set = set(passage_ids)

    cited_in_order: list[str] = []
    for chunk_id in _CITATION_RE.findall(answer):
        if chunk_id not in cited_in_order:
            cited_in_order.append(chunk_id)

    unknown = tuple(c for c in cited_in_order if c not in passage_id_set)
    unused = tuple(p for p in passage_ids if p not in cited_in_order)

    sentences = _sentences(answer)
    cited_sentence_count = sum(1 for s in sentences if _CITATION_RE.search(s))
    coverage = cited_sentence_count / len(sentences) if sentences else 0.0

    passed = len(unknown) == 0 and bool(sentences) and coverage >= minimum_coverage
    return CitationEvaluation(
        total_sentences=len(sentences),
        cited_sentences=cited_sentence_count,
        coverage=coverage,
        cited_chunk_ids=tuple(cited_in_order),
        unknown_citations=unknown,
        unused_chunk_ids=unused,
        passed=passed,
    )
