"""Standard retrieval-quality metrics over labelled cases (deterministic, no model call).

recall@k: share of the known-relevant chunks found in the top k.
MRR: reciprocal of the rank of the first relevant chunk (0 when none is returned).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence


def recall_at_k(retrieved_ids: Sequence[str], relevant_ids: Collection[str], k: int) -> float:
    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return 0.0
    return len(relevant.intersection(retrieved_ids[:k])) / len(relevant)


def reciprocal_rank(retrieved_ids: Sequence[str], relevant_ids: Collection[str]) -> float:
    relevant = set(relevant_ids)
    for position, chunk_id in enumerate(retrieved_ids, start=1):
        if chunk_id in relevant:
            return 1.0 / position
    return 0.0


def mean_reciprocal_rank(
    cases: Sequence[tuple[Sequence[str], Collection[str]]],
) -> float:
    """MRR over ``(retrieved_ids, relevant_ids)`` pairs."""
    if not cases:
        return 0.0
    return sum(reciprocal_rank(r, rel) for r, rel in cases) / len(cases)


def ndcg_at_k(retrieved_ids: Sequence[str], relevant_ids: Collection[str], k: int) -> float:
    """Normalised discounted cumulative gain with binary relevance.

    Rewards relevant results near the top: a relevant item at rank 1 counts for more than the same
    item at rank 5. 1.0 means every relevant item is ranked ahead of everything else.
    """
    import math

    relevant = set(relevant_ids)
    if not relevant or k <= 0:
        return 0.0
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, chunk_id in enumerate(retrieved_ids[:k], start=1)
        if chunk_id in relevant
    )
    ideal = sum(1.0 / math.log2(position + 1) for position in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


def hit_at_k(retrieved_ids: Sequence[str], relevant_ids: Collection[str], k: int) -> float:
    """1.0 when at least one relevant item is in the top k, else 0.0."""
    return 1.0 if set(relevant_ids).intersection(retrieved_ids[:k]) else 0.0


def unique_in_order(ids: Sequence[str]) -> list[str]:
    """Drop repeats, keeping first occurrence — used to turn ranked chunks into ranked documents."""
    return list(dict.fromkeys(ids))


def bootstrap_mean_ci(
    values: Sequence[float], *, n_boot: int = 5000, seed: int = 42
) -> tuple[float, float, float] | None:
    """(mean, low, high) with a 95% non-parametric bootstrap interval; ``None`` for no values."""
    import random

    if not values:
        return None
    rng = random.Random(seed)  # noqa: S311 - seeded statistics, not cryptography
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(n_boot))
    low = means[int(0.025 * n_boot)]
    high = means[min(int(0.975 * n_boot), n_boot - 1)]
    return sum(values) / n, low, high
