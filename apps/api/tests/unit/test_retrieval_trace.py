"""Unit tests for retrieval traces + chunk detail (Wave 2, item 1) — the service
records every hybrid search (legs, fusion scores, rerank scores, query type),
a trace-write failure never fails the search, and chunk detail is scoped to
its engagement."""

from __future__ import annotations

from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import (
    ChunkDetail,
    ChunkText,
    RetrievalTrace,
    SearchResult,
)


def _result(chunk_id: str, text: str, rank: float) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        document_id="d1",
        engagement_id="eng-1",
        text=text,
        rank=rank,
    )


class FakeChunkSearchIndex:
    def __init__(self, results: list[SearchResult]) -> None:
        self.results = results

    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        return self.results


class FakeChunkTextSource:
    def __init__(self, detail: ChunkDetail | None = None) -> None:
        self.detail = detail

    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        return []

    async def get_chunk_detail(self, *, chunk_id: str) -> ChunkDetail | None:
        return self.detail


class FakeEmbeddingGenerator:
    model_id = "fake-embedder-v1"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(t))] for t in texts]


class FakeChunkVectorIndex:
    def __init__(self, results: list[SearchResult]) -> None:
        self.results = results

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
        return self.results


class FakeTraceRepository:
    def __init__(self, *, fail_on_create: bool = False) -> None:
        self.traces: list[RetrievalTrace] = []
        self.fail_on_create = fail_on_create

    async def create(self, trace: RetrievalTrace) -> RetrievalTrace:
        if self.fail_on_create:
            raise RuntimeError("trace store down")
        self.traces.append(trace)
        return trace

    async def get(self, trace_id: str) -> RetrievalTrace | None:
        for trace in self.traces:
            if trace.id == trace_id:
                return trace
        return None

    async def list_for_engagement(
        self, engagement_id: str, *, limit: int = 50
    ) -> list[RetrievalTrace]:
        return [t for t in self.traces if t.engagement_id == engagement_id][:limit]


def _make_service(
    *,
    keyword: list[SearchResult],
    semantic: list[SearchResult],
    traces: FakeTraceRepository | None = None,
    detail: ChunkDetail | None = None,
) -> tuple[RetrievalService, FakeTraceRepository]:
    repo = traces if traces is not None else FakeTraceRepository()
    service = RetrievalService(
        chunk_search_index=FakeChunkSearchIndex(keyword),
        chunk_text_source=FakeChunkTextSource(detail),
        embedding_generator=FakeEmbeddingGenerator(),
        chunk_vector_index=FakeChunkVectorIndex(semantic),
        trace_repository=repo,
    )
    return service, repo


async def test_hybrid_search_records_a_full_trace() -> None:
    service, repo = _make_service(
        keyword=[_result("c1", "Meridian duplicate payment", 0.9)],
        semantic=[_result("c2", "Meridian invoice 2321.70", 0.8)],
    )
    results = await service.search_hybrid(
        engagement_id="eng-1",
        query="what was the Meridian duplicate amount?",
        limit=5,
        created_by="user-1",
    )
    assert len(repo.traces) == 1
    trace = repo.traces[0]
    assert trace.engagement_id == "eng-1"
    assert trace.query == "what was the Meridian duplicate amount?"
    assert trace.query_type == "exact_number"
    assert trace.top_k == 5
    assert trace.created_by == "user-1"
    assert [e.chunk_id for e in trace.keyword_leg] == ["c1"]
    assert [e.chunk_id for e in trace.semantic_leg] == ["c2"]
    assert {cid for cid, _ in trace.fused} == {"c1", "c2"}
    assert [cid for cid, _ in trace.reranked] == [r.chunk_id for r in results]
    assert trace.reranker == "local-lexical"
    assert all(r.reranker == "local-lexical" for r in results)


async def test_trace_query_type_is_conceptual_for_a_conceptual_question() -> None:
    service, repo = _make_service(keyword=[], semantic=[])
    await service.search_hybrid(
        engagement_id="eng-1",
        query="what does the vendor agreement say about duplicate payments?",
        limit=5,
    )
    assert repo.traces[0].query_type == "conceptual"


async def test_trace_write_failure_does_not_fail_the_search() -> None:
    service, _ = _make_service(
        keyword=[_result("c1", "Meridian duplicate payment", 0.9)],
        semantic=[],
        traces=FakeTraceRepository(fail_on_create=True),
    )
    results = await service.search_hybrid(
        engagement_id="eng-1", query="Meridian duplicate", limit=5
    )
    assert [r.chunk_id for r in results] == ["c1"]


async def test_get_trace_is_scoped_to_its_engagement() -> None:
    service, repo = _make_service(keyword=[], semantic=[])
    await service.search_hybrid(engagement_id="eng-1", query="x", limit=5)
    trace_id = repo.traces[0].id
    assert await service.get_retrieval_trace(trace_id=trace_id, engagement_id="eng-1") is not None
    assert await service.get_retrieval_trace(trace_id=trace_id, engagement_id="eng-2") is None
    assert await service.get_retrieval_trace(trace_id="missing", engagement_id="eng-1") is None


async def test_list_traces_returns_only_this_engagement() -> None:
    service, _ = _make_service(keyword=[], semantic=[])
    await service.search_hybrid(engagement_id="eng-1", query="x", limit=5)
    await service.search_hybrid(engagement_id="eng-2", query="y", limit=5)
    traces = await service.list_retrieval_traces(engagement_id="eng-1")
    assert len(traces) == 1
    assert traces[0].query == "x"


async def test_get_chunk_detail_is_scoped_to_its_engagement() -> None:
    detail = ChunkDetail(
        chunk_id="c1",
        document_id="d1",
        engagement_id="eng-1",
        text="Meridian invoice INV-10456",
        char_start=0,
        char_end=26,
        unit_type="invoice",
        unit_ref="INV-10456",
        page_number=1,
        line_start=3,
        line_end=3,
    )
    service, _ = _make_service(keyword=[], semantic=[], detail=detail)
    found = await service.get_chunk_detail(chunk_id="c1", engagement_id="eng-1")
    assert found is not None and found.unit_ref == "INV-10456"
    assert await service.get_chunk_detail(chunk_id="c1", engagement_id="eng-2") is None
