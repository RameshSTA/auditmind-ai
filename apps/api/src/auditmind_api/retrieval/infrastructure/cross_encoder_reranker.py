"""Adapter for the ``Reranker`` port: the real cross-encoder, run locally.

``cross-encoder/ms-marco-MiniLM-L-6-v2`` via ``sentence-transformers`` (already a
dependency of this service for BGE-M3) — a 6-layer MiniLM trained on MS MARCO
passage ranking, the standard lightweight cross-encoder for re-ranking a short
fused list. The model is loaded lazily on first use and cached process-wide
(``_load_model`` is ``lru_cache``d, the same pattern BGE-M3 uses), so a request
that never reranks never pays the load, and a second rerank in the same process
reuses the loaded weights.

Failure is explicit, never silent: if the model cannot be loaded (no cache, no
network, missing weights) or a predict call fails, :meth:`rerank` raises
:class:`RerankerUnavailableError` and the caller (``RetrievalService``) falls
back to the deterministic :class:`LocalReranker` and records the
``local-lexical`` label on the results — a degraded rerank a reviewer can see,
not a silently un-reranked list presented as cross-encoder output.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from auditmind_api.retrieval.application.reranker import (
    CROSS_ENCODER_LABEL,
    RerankerUnavailableError,
)
from auditmind_api.retrieval.domain.entities import RerankedResult, SearchResult

MODEL_ID = "cross-encoder/ms-marco-MiniLM-L-6-v2"


@lru_cache(maxsize=1)
def _load_model() -> Any:
    """Loads the cross-encoder once per process. Imported lazily so importing
    this module (and therefore the whole app) does not require
    ``sentence-transformers`` to be importable in an environment that only ever
    uses the local reranker."""
    from sentence_transformers import CrossEncoder

    return CrossEncoder(MODEL_ID)


class CrossEncoderReranker:
    """The real cross-encoder reranker (see module docstring)."""

    label = CROSS_ENCODER_LABEL

    def rerank(self, *, query: str, candidates: list[SearchResult]) -> list[RerankedResult]:
        if not candidates:
            return []
        try:
            model = _load_model()
            pairs = [(query, c.text) for c in candidates]
            scores = model.predict(pairs)
        except Exception as exc:  # noqa: BLE001 — any load/predict failure is a fallback, not a 500
            raise RerankerUnavailableError(f"Cross-encoder {MODEL_ID} unavailable: {exc}") from exc
        ranked = [
            RerankedResult(chunk_id=c.chunk_id, score=float(score))
            for c, score in zip(candidates, scores, strict=True)
        ]
        ranked.sort(key=lambda r: (-r.score, r.chunk_id))
        return ranked
