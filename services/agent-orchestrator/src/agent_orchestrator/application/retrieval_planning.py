"""Multi-query retrieval: split a multi-part task into focused sub-queries, search each, fuse.

A single query for "compare the Meridian invoices INV-10456 and INV-10461 and list who approved
each" retrieves a blend that matches neither part well. Splitting it into focused sub-queries and
fusing the ranked lists (reciprocal rank fusion) recovers passages a single query buries.

Deliberately deterministic: no model call, so it adds no cost or latency risk and is unit-testable.
A simple task yields exactly one query (the original), so behaviour for single-part tasks is
unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from agent_orchestrator.domain.entities import RetrievedChunk

MAX_SUB_QUERIES = 4
_RRF_K = 60
_MIN_PART_WORDS = 3

_ID_RE = re.compile(r"\b[A-Z]{2,5}-\d{3,}\b")
_PART_SPLIT_RE = re.compile(r"\?\s+|;\s+|\s+and then\s+|\s+as well as\s+|,?\s+and also\s+", re.I)


def decompose_task(task: str) -> list[str]:
    """The original task first, then up to ``MAX_SUB_QUERIES - 1`` focused sub-queries.

    Sub-queries come from splitting on sentence/clause boundaries, plus one query per document
    identifier (e.g. ``INV-10456``) so each referenced document is searched on its own.
    """
    original = " ".join(task.split())
    if not original:
        return []
    queries = [original]

    parts = [p.strip(" .?,") for p in _PART_SPLIT_RE.split(original)]
    parts = [p for p in parts if len(p.split()) >= _MIN_PART_WORDS]
    if len(parts) > 1:
        queries.extend(parts)

    ids = list(dict.fromkeys(_ID_RE.findall(original)))
    if len(ids) > 1:
        queries.extend(ids)

    unique: list[str] = []
    seen: set[str] = set()
    for q in queries:
        key = q.lower()
        if key not in seen:
            seen.add(key)
            unique.append(q)
    return unique[:MAX_SUB_QUERIES]


def fuse_chunk_lists(
    result_lists: Sequence[Sequence[RetrievedChunk]], limit: int
) -> list[RetrievedChunk]:
    """Reciprocal rank fusion across per-query result lists, de-duplicated by chunk id.

    A chunk found by several sub-queries outranks one found by a single query. The returned
    ``rank``/``fused_score`` is the fused score; the best per-leg ranks are kept.
    """
    scores: dict[str, float] = {}
    best: dict[str, RetrievedChunk] = {}
    for results in result_lists:
        for position, chunk in enumerate(results, start=1):
            scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1.0 / (_RRF_K + position)
            if chunk.chunk_id not in best:
                best[chunk.chunk_id] = chunk
    ordered = sorted(scores, key=lambda cid: (-scores[cid], cid))
    return [
        replace(best[cid], rank=scores[cid], fused_score=scores[cid]) for cid in ordered[:limit]
    ]
