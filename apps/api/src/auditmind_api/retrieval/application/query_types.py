"""Per-query-type classification for retrieval evaluation (Wave 2, item 1).

Retrieval quality is not one number: an exact-number question ("what was the
Meridian duplicate amount?") is answered by exactly one chunk containing that
number, and a miss is a total miss; a conceptual question ("what does the vendor
agreement say about duplicate payments?") is answered by any of several
passages, and near-misses still help. The standing evaluation set (agent
service) therefore measures the two types separately, and every retrieval trace
records the type the query was classified as, so a reviewer can slice recall by
type instead of averaging the two failure modes together.

The classifier is deliberately lexical and deterministic — a question is
``exact_number`` when it names a number, an invoice/amount/total, or asks
"how much / how many"; everything else is ``conceptual``. It is a routing
label for measurement, not a claim about the user's intent, and it never
changes what is retrieved.
"""

from __future__ import annotations

import re

EXACT_NUMBER = "exact_number"
CONCEPTUAL = "conceptual"

_NUMBER_RE = re.compile(r"\d")
_AMOUNT_WORDS_RE = re.compile(r"\b(amount|total|invoice|price|cost|paid|payment|balance|sum)\b")
_HOW_MUCH_RE = re.compile(r"\bhow\s+(much|many)\b")


def classify_query_type(query: str) -> str:
    """Classifies one query as ``exact_number`` or ``conceptual`` (see module docstring)."""
    lowered = query.lower()
    if _NUMBER_RE.search(lowered):
        return EXACT_NUMBER
    if _HOW_MUCH_RE.search(lowered):
        return EXACT_NUMBER
    # Whole-word match only: "duplicate payments" (plural, conceptual) must not
    # trip on the "payment" amount word.
    if _AMOUNT_WORDS_RE.search(lowered):
        return EXACT_NUMBER
    return CONCEPTUAL
