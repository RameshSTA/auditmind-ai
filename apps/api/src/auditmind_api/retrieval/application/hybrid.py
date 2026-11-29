"""Reciprocal rank fusion (RRF) for the retrieval hybrid search — pure, no I/O.

Fuses the keyword leg (ranked by ``ts_rank_cd``) and the semantic leg (ranked by cosine
similarity) without ever comparing their raw scores, which live on unrelated scales. Each
leg contributes ``1 / (k + rank_position)`` per chunk, with ``rank_position`` 1-based in
that leg's own ordering, and a chunk returned by both legs gets both contributions. The
default ``k = 60`` is the value from the original RRF paper (Cormack, Clarke & Büttcher,
SIGIR 2009), where it damps the influence of the very top ranks just enough that a chunk
ranked 1st in one leg does not automatically beat a chunk ranked 2nd in both.

Deterministic throughout: ties on fused score break by ``chunk_id`` ascending, so the same
two legs always produce the same order.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from auditmind_api.retrieval.domain.entities import SearchResult

DEFAULT_RRF_K = 60


@dataclass
class _Merged:
    result: SearchResult
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    fused_score: float = 0.0


def fuse_search_results(
    keyword_results: list[SearchResult],
    semantic_results: list[SearchResult],
    *,
    k: int = DEFAULT_RRF_K,
    limit: int = 20,
) -> list[SearchResult]:
    """Fuses two already-ranked legs into one list, sorted by fused score descending.

    ``fused_score(chunk) = sum over legs of 1 / (k + rank_position)``. A chunk in only one
    leg keeps just that leg's contribution; a chunk in neither leg cannot appear. Each
    result's ``rank`` is its fused score, and ``keyword_rank`` / ``semantic_rank`` record
    the 1-based position it held in each leg (``None`` when absent from that leg). Both
    legs empty returns an empty list, not an error — the same "search what's been indexed"
    behaviour the individual legs already have.
    """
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
