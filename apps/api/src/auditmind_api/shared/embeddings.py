"""Shared BGE-M3 embedding loader.

The embedding model is a cross-cutting capability, not a retrieval-owned one: the
query context's notebook hybrid-search cells need the same query embedding the
retrieval context's vector leg uses, and two copies of a multi-hundred-MB model
load in one process would be wasteful as well as a drift risk. So the load itself
lives here (the same "cross-cutting kernel" reasoning that put the shared audit
recorder in ``shared/`` in Phase 0); each context keeps its own small adapter
around it behind its own port.

The model id is the one constant both adapters already agreed on
(``BAAI/bge-m3``); changing it here changes it everywhere, deliberately.
"""

from __future__ import annotations

from functools import lru_cache

import anyio.to_thread
import numpy as np
from numpy.typing import NDArray
from sentence_transformers import SentenceTransformer

MODEL_ID = "BAAI/bge-m3"


@lru_cache(maxsize=1)
def _load_model() -> SentenceTransformer:
    """Loads the model once per process, not once per request — this is a
    multi-hundred-MB model load, the same "expensive singleton" treatment
    ``shared/database.py``'s engine gets, here applied to a model instead of a
    connection pool."""
    model: SentenceTransformer = SentenceTransformer(MODEL_ID)
    return model


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embeds texts with normalized BGE-M3 vectors. sentence-transformers'
    ``.encode()`` is synchronous, CPU-bound PyTorch inference — running it directly
    on the event loop would block every other in-flight request for however long
    inference takes, so it is offloaded to a worker thread, the same pattern
    FastAPI itself uses for sync dependencies."""
    embeddings = await anyio.to_thread.run_sync(_encode, texts)
    return [vector.tolist() for vector in embeddings]


def _encode(texts: list[str]) -> NDArray[np.float32]:
    model = _load_model()
    result: NDArray[np.float32] = model.encode(
        texts, convert_to_numpy=True, normalize_embeddings=True
    )
    return result
