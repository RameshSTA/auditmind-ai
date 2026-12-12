"""Post-generation citation verifier — the check that runs *after* a model writes
an answer, before the answer is shown as evidence-backed.

``application/retrieval_eval.py`` checks citation *hygiene* (every ``[chunk:<id>]``
resolves, enough sentences are cited). This module checks the next thing: does
each cited sentence actually follow from the passage it cites? Deterministically
and honestly labelled — a lexical/entailment *proxy*, not a judge model:

* a sentence is **supported** when it cites a supplied chunk and shares enough
  content with that chunk's text — token overlap (stopword-stripped) at or above
  the threshold, where a shared number only counts *with* that overlap (a
  number alone proves the amount appears, not that the sentence is about the
  passage — a sentence inventing a new claim that happens to reuse an amount
  must not pass on the amount alone), OR the sentence quotes a key phrase
  from the passage verbatim (a contiguous run of four or more words);
* **unsupported** when it cites a chunk but the overlap is below threshold, or
  cites a chunk id that was never supplied (a fabricated citation);
* **uncited** when it carries no citation at all.

``verify_citations`` returns the per-sentence verdicts plus a cleaned answer
with unsupported sentences dropped (``drop_unsupported=True``, the default for
drafts shown to a reviewer — an unsupported sentence is removed, not silently
kept; the verdict record says what was dropped and why). Uncited sentences are
kept but flagged in the verdicts: a sentence can be legitimately uncited
(a framing sentence), and dropping it would mangle the answer — the reviewer
sees the flag instead.

Scope, stated plainly: token overlap false-positives on paraphrase in both
directions — a true paraphrase with little shared vocabulary can score
unsupported, and a sentence can share vocabulary with its passage while
misstating it. The LLM-as-judge evaluator remains the semantic check; this
verifier is the cheap, always-on tripwire that catches invented numbers and
citations pointing at unrelated passages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_orchestrator.application.retrieval_eval import _CITATION_RE, _sentences
from agent_orchestrator.domain.entities import RetrievedChunk

_STOPWORDS = frozenset(
    """
    a an the and or of to in on for with by at from as is are was were be been being
    what which who whom whose when where why how much many did do does have has had
    show list find give tell me please can could would should i you he she it we they
    this that these those there here not no yes if then than so such into about over
    under between through during before after per
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)?")
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_WORD_RE = re.compile(r"[a-z0-9]+")

# A cited sentence counts as supported when its content-token overlap with the
# cited passage reaches this fraction of the sentence's content tokens — low
# on purpose (audit sentences quote figures and names, they rarely restate a
# whole passage). A shared number alone is NOT enough: the number must come
# with at least this overlap, so a sentence inventing a claim that happens to
# reuse an amount from the passage still fails.
_OVERLAP_THRESHOLD = 0.25

# A verbatim key phrase is a contiguous run of at least this many words from
# the sentence appearing verbatim in the cited passage — a quoted phrase is
# evidence the sentence is about the passage even when the rest of the
# sentence is the model's own framing (which keeps the overlap low).
_KEY_PHRASE_MIN_WORDS = 4


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def _key_phrase_match(sentence: str, chunk_text: str) -> str | None:
    """The longest verbatim run of sentence words found in the chunk, or
    ``None`` — a quoted key phrase is the third way a sentence can be
    supported, alongside token overlap (with or without a shared number)."""
    sentence_words = _words(sentence)
    chunk_words = _words(chunk_text)
    if len(sentence_words) < _KEY_PHRASE_MIN_WORDS or not chunk_words:
        return None
    chunk_runs = {
        tuple(chunk_words[i : i + _KEY_PHRASE_MIN_WORDS])
        for i in range(len(chunk_words) - _KEY_PHRASE_MIN_WORDS + 1)
    }
    best: str | None = None
    for i in range(len(sentence_words) - _KEY_PHRASE_MIN_WORDS + 1):
        window = tuple(sentence_words[i : i + _KEY_PHRASE_MIN_WORDS])
        if window not in chunk_runs:
            continue
        # Extend the match greedily while the longer run still appears
        # verbatim in the chunk, so the reason names the full phrase.
        phrase = " ".join(window)
        end = i + _KEY_PHRASE_MIN_WORDS
        while end < len(sentence_words):
            extended = tuple(sentence_words[i : end + 1])
            if any(
                extended == tuple(chunk_words[m : m + len(extended)])
                for m in range(len(chunk_words) - len(extended) + 1)
            ):
                phrase = " ".join(extended)
                end += 1
            else:
                break
        if best is None or len(phrase) > len(best):
            best = phrase
    return best


def _content_tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS}


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").strip(",") for n in _NUMBER_RE.findall(text)}


@dataclass(frozen=True)
class SentenceVerdict:
    """One sentence's verification outcome."""

    sentence: str
    cited_chunk_ids: tuple[str, ...]
    verdict: str  # "supported" | "unsupported" | "uncited"
    overlap: float
    reason: str


@dataclass(frozen=True)
class CitationVerification:
    """The whole answer's verification — verdicts per sentence plus the
    cleaned answer (unsupported sentences dropped)."""

    verdicts: tuple[SentenceVerdict, ...]
    cleaned_answer: str

    @property
    def supported_count(self) -> int:
        return sum(1 for v in self.verdicts if v.verdict == "supported")

    @property
    def unsupported_count(self) -> int:
        return sum(1 for v in self.verdicts if v.verdict == "unsupported")

    @property
    def uncited_count(self) -> int:
        return sum(1 for v in self.verdicts if v.verdict == "uncited")

    @property
    def citation_accuracy(self) -> float:
        """Fraction of *cited* sentences that are supported — the number the
        standing evaluation set publishes. 1.0 when nothing was cited and
        nothing was claimed (an empty answer scores 0.0 only via the
        sentence count: no sentences means no accuracy to measure)."""
        cited = [v for v in self.verdicts if v.verdict != "uncited"]
        if not cited:
            return 1.0 if not self.verdicts else 0.0
        return sum(1 for v in cited if v.verdict == "supported") / len(cited)

    def to_dict(self) -> dict[str, object]:
        return {
            "supported": self.supported_count,
            "unsupported": self.unsupported_count,
            "uncited": self.uncited_count,
            "citation_accuracy": self.citation_accuracy,
            "sentences": [
                {
                    "sentence": v.sentence,
                    "cited_chunk_ids": list(v.cited_chunk_ids),
                    "verdict": v.verdict,
                    "overlap": v.overlap,
                    "reason": v.reason,
                }
                for v in self.verdicts
            ],
        }


def _sentence_supported(sentence: str, chunk_text: str) -> tuple[bool, float, str]:
    sentence_tokens = _content_tokens(sentence)
    if not sentence_tokens:
        return False, 0.0, "sentence has no content tokens"
    chunk_tokens = _content_tokens(chunk_text)
    overlap = len(sentence_tokens & chunk_tokens) / len(sentence_tokens)
    shared_numbers = _numbers(sentence) & _numbers(chunk_text)
    if overlap >= _OVERLAP_THRESHOLD:
        if shared_numbers:
            return (
                True,
                overlap,
                f"token overlap {overlap:.2f} and shared number(s): "
                f"{sorted(shared_numbers)[:3]}",
            )
        return True, overlap, f"token overlap {overlap:.2f}"
    if shared_numbers:
        # A shared amount alone does not support the sentence: the amount
        # proves a figure appears in the passage, not that the sentence's
        # claim is about it — a sentence inventing a new claim that happens
        # to reuse the passage's amount fails here.
        return (
            False,
            overlap,
            f"shared number(s) {sorted(shared_numbers)[:3]} but token "
            f"overlap {overlap:.2f} below {_OVERLAP_THRESHOLD}",
        )
    key_phrase = _key_phrase_match(sentence, chunk_text)
    if key_phrase is not None:
        return True, overlap, f"verbatim key phrase: {key_phrase!r}"
    return False, overlap, f"token overlap {overlap:.2f} below {_OVERLAP_THRESHOLD}"


def verify_citations(
    answer: str,
    passages: list[RetrievedChunk] | tuple[RetrievedChunk, ...],
    *,
    drop_unsupported: bool = True,
) -> CitationVerification:
    """Verifies every sentence of ``answer`` against the passages it cites
    (see module docstring)."""
    by_id = {c.chunk_id: c.text for c in passages}
    verdicts: list[SentenceVerdict] = []
    kept: list[str] = []
    for sentence in _sentences(answer):
        cited = tuple(dict.fromkeys(_CITATION_RE.findall(sentence)))
        if not cited:
            verdicts.append(
                SentenceVerdict(
                    sentence=sentence,
                    cited_chunk_ids=(),
                    verdict="uncited",
                    overlap=0.0,
                    reason="no citation",
                )
            )
            kept.append(sentence)
            continue
        best_overlap = 0.0
        supported_by: str | None = None
        support_reason = ""
        best_reason = ""
        unknown = [cid for cid in cited if cid not in by_id]
        for chunk_id in cited:
            if chunk_id not in by_id:
                continue
            supported, overlap, reason = _sentence_supported(sentence, by_id[chunk_id])
            if overlap >= best_overlap:
                # The closest passage's reason is the informative one for
                # an unsupported sentence (e.g. "shared number but overlap
                # below threshold"), not a generic fallback.
                best_overlap = overlap
                best_reason = reason
            if supported and supported_by is None:
                supported_by = chunk_id
                support_reason = reason
        if unknown:
            verdicts.append(
                SentenceVerdict(
                    sentence=sentence,
                    cited_chunk_ids=cited,
                    verdict="unsupported",
                    overlap=best_overlap,
                    reason=f"cites unknown chunk(s): {unknown}",
                )
            )
        elif supported_by is not None:
            verdicts.append(
                SentenceVerdict(
                    sentence=sentence,
                    cited_chunk_ids=cited,
                    verdict="supported",
                    overlap=best_overlap,
                    reason=f"supported by {supported_by}: {support_reason}",
                )
            )
            kept.append(sentence)
        else:
            verdicts.append(
                SentenceVerdict(
                    sentence=sentence,
                    cited_chunk_ids=cited,
                    verdict="unsupported",
                    overlap=best_overlap,
                    reason=(
                        support_reason or best_reason or "no cited passage supports this sentence"
                    ),
                )
            )
            if not drop_unsupported:
                kept.append(sentence)
    return CitationVerification(verdicts=tuple(verdicts), cleaned_answer=" ".join(kept).strip())
