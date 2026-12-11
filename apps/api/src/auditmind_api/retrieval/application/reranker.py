"""Reranking for hybrid search — the stage after RRF fusion, before the answer.

RRF (``application/hybrid.py``, k=60) fuses the keyword and semantic legs without ever
comparing their raw scores, but it is still only a rank combiner: a chunk ranked 2nd in
both legs can outrank a chunk that actually answers the question. The reranker scores
the fused shortlist *against the query text itself* and re-orders it, so the top-K a
model (or a user) sees is ordered by query relevance, not by leg agreement.

Two implementations, one port (``domain/ports.py::Reranker``):

* :class:`LocalReranker` — deterministic, no model, no network: token overlap between
  query and chunk (stopword-stripped, IDF-weighted over the shortlist), plus a bonus
  for exact-number matches (an exact-number question — "what was the Meridian duplicate
  amount?" — must rank the chunk containing ``$2,321.70`` first) and for exact-phrase
  matches. Honestly labelled ``local-lexical`` wherever it is reported: it is a lexical
  reranker, NOT a cross-encoder, and must never be described as one.
* :class:`CrossEncoderReranker` — in ``infrastructure/cross_encoder_reranker.py``: the
  real cross-encoder (``cross-encoder/ms-marco-MiniLM-L-6-v2`` via ``sentence-transformers``,
  already a dependency of this service for BGE-M3). It is the production reranker; the
  local one is its offline fallback when the model cannot be loaded (no cache, no
  network) and the swap-in point is exactly this port — nothing above it knows which
  implementation scored a result, only the ``reranker`` label recorded on it.
"""

from __future__ import annotations

import math
import re

from auditmind_api.retrieval.domain.entities import RerankedResult, SearchResult
from auditmind_api.retrieval.domain.ports import Reranker

LOCAL_RERANKER_LABEL = "local-lexical"
CROSS_ENCODER_LABEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


class RerankerUnavailableError(RuntimeError):
    """A model-backed reranker could not load or score — the caller falls back
    to the local lexical reranker and records that label (see the
    cross-encoder adapter's docstring). Lives here (application layer) so the
    service can catch it without importing infrastructure."""


_STOPWORDS = frozenset(
    """
    a an the and or of to in on for with by at from as is are was were be been being
    what which who whom whose when where why how much many did do does have has had
    show list find give tell me please can could would should i you he she it we they
    this that these those there here not no yes if then than so such into about over
    under between through during before after per per
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)?")
# Full amounts, thousands separators included: "2,321.70" is one number, not
# "2,321" + "70". Normalised (commas stripped) before comparison, so a query
# asking for 2321.70 matches a chunk writing $2,321.70.
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _norm_number(raw: str) -> str:
    return raw.replace(",", "").strip(",")


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS]


class LocalReranker:
    """Deterministic lexical reranker (see module docstring — NOT a cross-encoder).

    Score per candidate = IDF-weighted query-token overlap with the chunk, plus
    +1.0 per distinct query number that also appears in the chunk (exact-number
    questions), plus +0.5 when the full query phrase (stopwords stripped) appears
    verbatim in the chunk. Ties break by chunk_id ascending, so reranking is
    fully reproducible. Scores are comparable *within* one query only — they are
    a ranking signal, not a calibrated relevance probability.
    """

    label = LOCAL_RERANKER_LABEL

    def rerank(self, *, query: str, candidates: list[SearchResult]) -> list[RerankedResult]:
        query_tokens = _tokens(query)
        if not candidates:
            return []
        if not query_tokens:
            return [RerankedResult(chunk_id=c.chunk_id, score=0.0) for c in candidates]
        doc_freq: dict[str, int] = {}
        chunk_tokens: dict[str, list[str]] = {}
        for candidate in candidates:
            tokens = _tokens(candidate.text)
            chunk_tokens[candidate.chunk_id] = tokens
            for token in set(tokens):
                doc_freq[token] = doc_freq.get(token, 0) + 1
        n_docs = len(candidates)
        query_numbers = {_norm_number(n) for n in _NUMBER_RE.findall(query.lower())}
        query_phrase = " ".join(query_tokens)
        scored: list[RerankedResult] = []
        for candidate in candidates:
            tokens = chunk_tokens[candidate.chunk_id]
            token_set = set(tokens)
            overlap = 0.0
            for token in set(query_tokens):
                if token in token_set:
                    idf = math.log(1 + n_docs / doc_freq.get(token, 1))
                    overlap += idf
            norm = overlap / max(1, len(set(query_tokens)))
            chunk_numbers = {_norm_number(n) for n in _NUMBER_RE.findall(candidate.text.lower())}
            number_bonus = float(len(query_numbers & chunk_numbers))
            phrase_bonus = 0.5 if query_phrase and query_phrase in " ".join(tokens) else 0.0
            scored.append(
                RerankedResult(
                    chunk_id=candidate.chunk_id,
                    score=norm + number_bonus + phrase_bonus,
                )
            )
        scored.sort(key=lambda r: (-r.score, r.chunk_id))
        return scored


def rerank_fused_shortlist(
    *,
    query: str,
    fused: list[SearchResult],
    reranker: Reranker,
    limit: int,
) -> list[SearchResult]:
    """Re-orders a fused shortlist with ``reranker`` and returns the top ``limit``.

    Each returned result carries its ``rerank_score`` and the ``reranker`` label, so a
    reviewer can see exactly how the final order was produced. Candidates the reranker
    does not score keep their fused order at the tail (a reranker must never drop
    evidence silently). Ties on rerank score keep fused order — the reranker
    re-orders by relevance, it does not re-decide ties the fusion already settled.
    """
    from dataclasses import replace

    reranked = reranker.rerank(query=query, candidates=fused)
    scores = {r.chunk_id: r.score for r in reranked}
    label = reranker.label
    fused_position = {c.chunk_id: i for i, c in enumerate(fused)}
    ordered = sorted(
        fused,
        key=lambda c: (
            -(scores[c.chunk_id] if c.chunk_id in scores else float("-inf")),
            fused_position[c.chunk_id],
        ),
    )
    return [
        replace(
            c,
            rerank_score=scores.get(c.chunk_id),
            reranker=label if c.chunk_id in scores else None,
        )
        for c in ordered[:limit]
    ]
