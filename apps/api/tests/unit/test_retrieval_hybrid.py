"""Unit tests for RRF hybrid search — the pure fusion function and
``RetrievalService.search_hybrid`` against in-memory fakes."""

from __future__ import annotations

import pytest

from auditmind_api.retrieval.application.hybrid import fuse_search_results
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import ChunkText, SearchResult


def _result(chunk_id: str, rank: float) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        document_id="d1",
        engagement_id="eng-1",
        text=f"text-{chunk_id}",
        rank=rank,
    )


# --- fuse_search_results -------------------------------------------------------


def test_fuse_both_legs_chunk_in_both_gets_both_contributions() -> None:
    # keyword: a(1), b(2), c(3); semantic: b(1) only. k=60:
    # a = 1/61, b = 1/62 + 1/61, c = 1/63  ->  b, a, c.
    fused = fuse_search_results(
        [_result("a", 0.9), _result("b", 0.8), _result("c", 0.7)],
        [_result("b", 0.95)],
    )

    assert [r.chunk_id for r in fused] == ["b", "a", "c"]
    assert fused[0].keyword_rank == 2
    assert fused[0].semantic_rank == 1
    assert fused[0].fused_score == pytest.approx(1 / 62 + 1 / 61)
    assert fused[0].rank == fused[0].fused_score
    assert fused[1].keyword_rank == 1
    assert fused[1].semantic_rank is None
    assert fused[1].fused_score == pytest.approx(1 / 61)
    assert fused[2].keyword_rank == 3
    assert fused[2].semantic_rank is None


def test_fuse_one_leg_only_keeps_that_legs_order() -> None:
    fused = fuse_search_results([_result("x", 0.9), _result("y", 0.8)], [])

    assert [r.chunk_id for r in fused] == ["x", "y"]
    assert fused[0].semantic_rank is None
    assert fused[0].fused_score == pytest.approx(1 / 61)

    fused = fuse_search_results([], [_result("x", 0.9), _result("y", 0.8)])

    assert [r.chunk_id for r in fused] == ["x", "y"]
    assert fused[0].keyword_rank is None
    assert fused[0].semantic_rank == 1


def test_fuse_both_legs_empty_returns_empty_not_an_error() -> None:
    assert fuse_search_results([], []) == []


def test_fuse_ties_break_deterministically_by_chunk_id() -> None:
    # Each chunk is rank 1 in exactly one leg, so both fused scores are 1/61.
    fused = fuse_search_results([_result("c2", 0.9)], [_result("c1", 0.9)])

    assert [r.chunk_id for r in fused] == ["c1", "c2"]
    assert fused[0].fused_score == fused[1].fused_score


def test_fuse_k_sensitivity_changes_the_order() -> None:
    # keyword: a(1), b(2); semantic: c(1), b(2).
    # a = 1/(k+1); b = 2/(k+2). At k=0 they tie (1.0 each, chunk_id breaks it: a first);
    # at k=60 b (2/62) clearly beats a (1/61).
    keyword = [_result("a", 0.9), _result("b", 0.8)]
    semantic = [_result("c", 0.95), _result("b", 0.85)]

    assert fuse_search_results(keyword, semantic, k=0)[0].chunk_id == "a"
    assert fuse_search_results(keyword, semantic, k=60)[0].chunk_id == "b"


def test_fuse_limit_truncates_after_fusion() -> None:
    fused = fuse_search_results(
        [_result("a", 0.9), _result("b", 0.8), _result("c", 0.7)],
        [_result("b", 0.95)],
        limit=2,
    )

    assert [r.chunk_id for r in fused] == ["b", "a"]


# --- RetrievalService.search_hybrid --------------------------------------------


class FakeChunkSearchIndex:
    def __init__(self, results: list[SearchResult] | None = None) -> None:
        self.results = results or []
        self.calls: list[tuple[str, str, int]] = []

    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        self.calls.append((engagement_id, query, limit))
        return self.results


class FakeChunkTextSource:
    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        return []


class FakeEmbeddingGenerator:
    model_id = "fake-embedder-v1"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [[float(len(t))] for t in texts]


class FakeChunkVectorIndex:
    def __init__(self, results: list[SearchResult] | None = None) -> None:
        self.results = results or []
        self.search_calls: list[tuple[str, str, list[float], int]] = []

    async def upsert_embeddings(
        self,
        *,
        engagement_id: str,
        model_id: str,
        embeddings: list[tuple[str, list[float]]],
    ) -> int:
        return len(embeddings)

    async def search(
        self,
        *,
        engagement_id: str,
        model_id: str,
        query_embedding: list[float],
        limit: int = 20,
    ) -> list[SearchResult]:
        self.search_calls.append((engagement_id, model_id, query_embedding, limit))
        return self.results


def _make_service(
    *,
    keyword_results: list[SearchResult] | None = None,
    semantic_results: list[SearchResult] | None = None,
) -> tuple[RetrievalService, FakeChunkSearchIndex, FakeChunkVectorIndex, FakeEmbeddingGenerator]:
    index = FakeChunkSearchIndex(results=keyword_results)
    vector_index = FakeChunkVectorIndex(results=semantic_results)
    generator = FakeEmbeddingGenerator()
    service = RetrievalService(
        chunk_search_index=index,
        chunk_text_source=FakeChunkTextSource(),
        embedding_generator=generator,
        chunk_vector_index=vector_index,
    )
    return service, index, vector_index, generator


async def test_search_hybrid_fuses_both_legs() -> None:
    service, index, vector_index, generator = _make_service(
        keyword_results=[_result("c1", 0.5), _result("c2", 0.4)],
        semantic_results=[_result("c2", 0.9), _result("c3", 0.8)],
    )

    results = await service.search_hybrid(engagement_id="eng-1", query="fraud", limit=10)

    # c2 = 1/62 + 1/61, c1 = 1/61, c3 = 1/62.
    assert [r.chunk_id for r in results] == ["c2", "c1", "c3"]
    assert results[0].fused_score == pytest.approx(1 / 62 + 1 / 61)
    assert results[0].rank == results[0].fused_score
    assert results[0].keyword_rank == 2
    assert results[0].semantic_rank == 1
    assert index.calls == [("eng-1", "fraud", 10)]
    assert vector_index.search_calls == [("eng-1", "fake-embedder-v1", [5.0], 10)]
    assert generator.calls == [["fraud"]]


async def test_search_hybrid_both_legs_empty_returns_empty() -> None:
    service, _, _, _ = _make_service()

    assert await service.search_hybrid(engagement_id="eng-1", query="fraud") == []


async def test_search_hybrid_defaults_limit_and_k() -> None:
    service, index, vector_index, _ = _make_service(
        keyword_results=[_result("c1", 0.5)],
    )

    results = await service.search_hybrid(engagement_id="eng-1", query="fraud")

    assert index.calls == [("eng-1", "fraud", 20)]
    assert vector_index.search_calls[0][3] == 20
    assert results[0].fused_score == pytest.approx(1 / 61)  # k=60 default


async def test_search_hybrid_k_is_passed_through() -> None:
    service, _, _, _ = _make_service(keyword_results=[_result("c1", 0.5)])

    results = await service.search_hybrid(engagement_id="eng-1", query="fraud", k=5)

    assert results[0].fused_score == pytest.approx(1 / 6)
