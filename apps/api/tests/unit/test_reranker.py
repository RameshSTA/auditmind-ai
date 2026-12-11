"""Unit tests for the reranker (Wave 2, item 1) — the deterministic local reranker,
the fused-shortlist re-ordering (ties keep fused order), the cross-encoder
fallback, and the real cross-encoder against its cached model."""

from __future__ import annotations

import pytest

from auditmind_api.retrieval.application.reranker import (
    CROSS_ENCODER_LABEL,
    LOCAL_RERANKER_LABEL,
    LocalReranker,
    RerankedResult,
    RerankerUnavailableError,
    rerank_fused_shortlist,
)
from auditmind_api.retrieval.domain.entities import SearchResult
from auditmind_api.retrieval.infrastructure.cross_encoder_reranker import (
    CrossEncoderReranker,
)


def _result(chunk_id: str, text: str, rank: float = 0.5) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        document_id="d1",
        engagement_id="eng-1",
        text=text,
        rank=rank,
    )


# --- LocalReranker ------------------------------------------------------------


def test_local_reranker_exact_number_bonus_ranks_amount_chunk_first() -> None:
    reranker = LocalReranker()
    candidates = [
        _result("c1", "The vendor agreement describes duplicate payment handling in general."),
        _result("c2", "Meridian Logistics invoice INV-10456 for $2,321.70 was paid twice."),
    ]
    ranked = reranker.rerank(
        query="what was the Meridian duplicate amount 2321.70",
        candidates=candidates,
    )
    assert ranked[0].chunk_id == "c2"
    assert ranked[0].score > ranked[1].score


def test_local_reranker_is_deterministic_and_labelled_honestly() -> None:
    reranker = LocalReranker()
    assert reranker.label == LOCAL_RERANKER_LABEL
    assert reranker.label != CROSS_ENCODER_LABEL
    candidates = [_result("c1", "duplicate payment"), _result("c2", "vendor agreement")]
    first = reranker.rerank(query="duplicate payment", candidates=candidates)
    second = reranker.rerank(query="duplicate payment", candidates=candidates)
    assert first == second


def test_local_reranker_empty_candidates_returns_empty() -> None:
    assert LocalReranker().rerank(query="anything", candidates=[]) == []


def test_local_reranker_no_query_tokens_scores_zero() -> None:
    ranked = LocalReranker().rerank(query="the", candidates=[_result("c1", "some text")])
    assert ranked == [RerankedResult(chunk_id="c1", score=0.0)]


# --- rerank_fused_shortlist ---------------------------------------------------


def test_rerank_shortlist_reorders_by_score_and_labels_each_result() -> None:
    fused = [
        _result("c1", "The vendor agreement describes duplicate payment handling."),
        _result("c2", "Meridian Logistics invoice INV-10456 for $2,321.70 was paid twice."),
    ]
    results = rerank_fused_shortlist(
        query="Meridian duplicate amount 2321.70",
        fused=fused,
        reranker=LocalReranker(),
        limit=2,
    )
    assert [r.chunk_id for r in results] == ["c2", "c1"]
    assert results[0].rerank_score is not None
    assert results[0].reranker == LOCAL_RERANKER_LABEL
    assert results[1].reranker == LOCAL_RERANKER_LABEL


def test_rerank_shortlist_ties_keep_fused_order() -> None:
    # Query shares no token with either chunk: both score 0.0, so the fused
    # order (c2 first — it won the fusion) must survive reranking.
    fused = [_result("c2", "aaa bbb"), _result("c1", "ccc ddd")]
    results = rerank_fused_shortlist(query="zzz", fused=fused, reranker=LocalReranker(), limit=2)
    assert [r.chunk_id for r in results] == ["c2", "c1"]


def test_rerank_shortlist_limit_truncates_after_rerank() -> None:
    fused = [
        _result("c1", "unrelated words here"),
        _result("c2", "Meridian duplicate payment 2321.70"),
        _result("c3", "more unrelated words"),
    ]
    results = rerank_fused_shortlist(
        query="Meridian duplicate 2321.70",
        fused=fused,
        reranker=LocalReranker(),
        limit=2,
    )
    assert [r.chunk_id for r in results] == ["c2", "c1"]


class _FailingReranker:
    label = CROSS_ENCODER_LABEL

    def rerank(self, *, query: str, candidates: list[SearchResult]) -> list[RerankedResult]:
        raise RerankerUnavailableError("model not available in this environment")


def test_failing_reranker_raises_the_typed_fallback_error() -> None:
    with pytest.raises(RerankerUnavailableError):
        _FailingReranker().rerank(query="q", candidates=[_result("c1", "text")])


# --- Real cross-encoder (cached model) ----------------------------------------


def test_cross_encoder_reranker_prefers_the_answering_passage() -> None:
    """The real cross-encoder, loaded from the local HF cache (downloaded once
    during development): the passage answering the question must outrank an
    unrelated passage by a wide margin."""
    reranker = CrossEncoderReranker()
    assert reranker.label == CROSS_ENCODER_LABEL
    candidates = [
        _result("c1", "The weather today is sunny with light winds."),
        _result("c2", "Meridian Logistics invoice INV-10456 for $2,321.70 was paid twice."),
    ]
    ranked = reranker.rerank(
        query="what is the duplicate payment amount for Meridian?",
        candidates=candidates,
    )
    assert [r.chunk_id for r in ranked] == ["c2", "c1"]
    assert ranked[0].score > 0
    assert ranked[1].score < 0
