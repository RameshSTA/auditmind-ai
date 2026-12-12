"""Adapter for the ``EmbeddingGenerator`` port: BGE-M3, run locally via ``sentence-transformers``.

**Deviation, documented deliberately:** the longer-term design routes embedding calls through the
same gateway generation calls use, sharing its rate-limit and cost-tracking policy. No such gateway
exists yet — it's Agent Orchestration territory (``services/agent-orchestrator``, still a
placeholder), blocked on an LLM provider decision entirely separate from this context's scope.
Rather than block the vector-embedding leg on that decision, this adapter runs BGE-M3 in-process
via ``sentence-transformers`` — the same "build the buildable slice, defer the infra-gated part"
choice made for OCR/parsing (pure-Python parsers instead of a cloud document-intelligence service).
Swapping this adapter for a gateway-routed one later is exactly that: a swap behind the same
``EmbeddingGenerator`` port, not a redesign.

The model load itself lives in ``shared/embeddings.py`` — the query context's notebook
hybrid-search cells need the same embedding, and one process must not load the same
multi-hundred-MB model twice.
"""

from __future__ import annotations

from auditmind_api.shared.embeddings import MODEL_ID, embed_texts


class BgeM3EmbeddingGenerator:
    model_id = MODEL_ID

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await embed_texts(texts)
