"""Reciprocal rank fusion (RRF) for the query context's hybrid-search cells — pure, no I/O.

The same formula the retrieval context uses (``retrieval/application/hybrid.py``,
Cormack, Clarke & Büttcher, SIGIR 2009, ``k = 60``): each leg contributes
``1 / (k + rank_position)`` per chunk, 1-based in that leg's own ordering, and a
chunk returned by both legs gets both contributions. Raw scores are never
compared across legs — they live on unrelated scales. Ties break by ``chunk_id``
ascending, so the same two legs always produce the same order. Kept as this
context's own small implementation rather than importing retrieval's, per the
bounded-context convention (a context that needs another context's behaviour
defines its own minimal version).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from auditmind_api.query.domain.entities import HybridSearchResult

DEFAULT_RRF_K = 60


@dataclass
class _Merged:
    result: HybridSearchResult
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    fused_score: float = 0.0


def fuse_rankings(
    keyword_results: list[HybridSearchResult],
    semantic_results: list[HybridSearchResult],
    *,
    k: int = DEFAULT_RRF_K,
    limit: int = 20,
) -> list[HybridSearchResult]:
    """Fuses two already-ranked legs into one list, sorted by fused score descending."""
    merged: dict[str, _Merged] = {}
    for leg_results, is_keyword in ((keyword_results, True), (semantic_results, False)):
        for position, result in enumerate(leg_results, start=1):
            entry = merged.get(result.chunk_id)
            if entry is None:
                entry = _Merged(result=result)
                merged[result.chunk_id] = entry
            if is_keyword:
                entry.keyword_rank = position
            else:
                entry.semantic_rank = position
            entry.fused_score += 1.0 / (k + position)

    fused = [
        replace(
            entry.result,
            rank=entry.fused_score,
            keyword_rank=entry.keyword_rank,
            semantic_rank=entry.semantic_rank,
            fused_score=entry.fused_score,
        )
        for entry in merged.values()
    ]
    fused.sort(key=lambda r: (-(r.fused_score or 0.0), r.chunk_id))
    return fused[:limit]
