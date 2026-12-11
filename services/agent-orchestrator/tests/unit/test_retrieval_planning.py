from __future__ import annotations

from agent_orchestrator.application.retrieval_metrics import (
    mean_reciprocal_rank,
    recall_at_k,
    reciprocal_rank,
)
from agent_orchestrator.application.retrieval_planning import (
    MAX_SUB_QUERIES,
    decompose_task,
    fuse_chunk_lists,
)
from agent_orchestrator.domain.entities import RetrievedChunk


def _chunk(cid: str, rank: float = 0.01) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=cid, document_id="d-" + cid, text=cid, rank=rank)


def test_simple_task_is_one_query_unchanged() -> None:
    assert decompose_task("Who approved the Meridian payment?") == [
        "Who approved the Meridian payment?"
    ]


def test_empty_task_has_no_queries() -> None:
    assert decompose_task("   ") == []


def test_multi_part_task_adds_focused_sub_queries() -> None:
    task = "Find the Meridian duplicate payment; list who approved each invoice"
    queries = decompose_task(task)
    assert queries[0] == task
    assert "Find the Meridian duplicate payment" in queries
    assert "list who approved each invoice" in queries


def test_each_referenced_document_id_gets_its_own_query() -> None:
    queries = decompose_task("Compare INV-10456 with INV-10461")
    assert "INV-10456" in queries and "INV-10461" in queries


def test_sub_queries_are_capped_and_unique() -> None:
    task = "a b c d; e f g h; i j k l; m n o p; q r s t; INV-1001 INV-1002 INV-1003"
    queries = decompose_task(task)
    assert len(queries) <= MAX_SUB_QUERIES
    assert len({q.lower() for q in queries}) == len(queries)


def test_fusion_prefers_chunks_found_by_several_queries() -> None:
    fused = fuse_chunk_lists([[_chunk("a"), _chunk("b")], [_chunk("c"), _chunk("b")]], limit=3)
    assert fused[0].chunk_id == "b"
    assert {c.chunk_id for c in fused} == {"a", "b", "c"}
    assert fused[0].rank == fused[0].fused_score


def test_fusion_dedupes_and_respects_limit() -> None:
    fused = fuse_chunk_lists([[_chunk("a"), _chunk("b")], [_chunk("a"), _chunk("c")]], limit=2)
    assert len(fused) == 2
    assert len({c.chunk_id for c in fused}) == 2


def test_retrieval_metrics() -> None:
    assert recall_at_k(["x", "a", "y"], {"a", "b"}, 2) == 0.5
    assert recall_at_k([], {"a"}, 5) == 0.0
    assert recall_at_k(["a"], set(), 5) == 0.0
    assert reciprocal_rank(["x", "a"], {"a"}) == 0.5
    assert reciprocal_rank(["x"], {"a"}) == 0.0
    assert mean_reciprocal_rank([(["a"], {"a"}), (["x", "a"], {"a"})]) == 0.75
    assert mean_reciprocal_rank([]) == 0.0


def test_ndcg_hit_and_bootstrap() -> None:
    from agent_orchestrator.application.retrieval_metrics import (
        bootstrap_mean_ci,
        hit_at_k,
        ndcg_at_k,
        unique_in_order,
    )

    assert ndcg_at_k(["a", "b"], {"a", "b"}, 5) == 1.0
    assert ndcg_at_k(["x", "a"], {"a"}, 5) < 1.0
    assert ndcg_at_k(["a"], set(), 5) == 0.0
    assert hit_at_k(["x", "a"], {"a"}, 1) == 0.0
    assert hit_at_k(["x", "a"], {"a"}, 2) == 1.0
    assert unique_in_order(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]
    assert bootstrap_mean_ci([]) is None
    mean, low, high = bootstrap_mean_ci([1.0, 1.0, 0.0, 1.0]) or (0.0, 0.0, 0.0)
    assert low <= mean <= high
    assert bootstrap_mean_ci([1.0, 1.0, 1.0]) == (1.0, 1.0, 1.0)
