"""LLM verbalisation of anomaly explanations (Wave B) — the agent-orchestrator
side of the contract ``apps/api``'s gateway leg POSTs to.

The deterministic engine in ``apps/api`` (``risk/application/
anomaly_explanations.py``) produces the score and the factual drivers; this
service only *verbalises* them. The model is handed the engine's drivers and
numbers and nothing else, and is told to cite every factual claim as
``[driver:<id>]`` and to add no driver, number, or fact not listed. The
returned text is then checked here, before it leaves this service:

* every ``[driver:<id>]`` citation must name a driver the caller supplied —
  citing one the engine did not produce is the unfaithful-rationalisation
  defect Wave 8's ``validate_verbalisation`` exists to catch, and the
  caller re-validates it again on its side before showing anything;
* every money amount and unit figure in the reply must come from the
  material handed to the model — the summary, the driver lines, or the
  numbers dict. A number the engine never produced is an invented fact,
  and the reply is an abstention exactly like a cited-but-unproduced
  driver. This mirrors the caller-side check in ``apps/api``
  (``risk/application/llm_verbalisation.py``: ``validate_verbalisation_numbers``),
  which enforces the same rule before anything is shown; plain integers
  are not checked, by the same reasoning there — they are too noisy to
  attribute, and the amounts that change an audit decision are the money
  and unit figures. The reply's driver citations (``[driver:<id>]``) are
  stripped before the check, so a numeric driver id is never mistaken for
  a claimed figure;
* an empty reply, or a reply of exactly ``ABSTAIN``, is an abstention, not
  a verbalisation.

An abstention is returned as data (``abstained=True`` with the reason), never
raised: the caller falls back to the deterministic verbalisation, which is
always available. No live call has been made here — no provider keys exist
in this environment — so the cost is priced from the gateway config when the
alias is priced there, and reported as unknown (``None``) when it is not.

The call routes through the governed model router (``audit-primary``), is
metered into the request usage ledger by the route, and is refused while the
kill-switch is engaged — the route checks the switch before calling this
service, exactly like the vision second reader.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

#: The governed router alias that verbalises anomaly explanations.
VERBALISATION_MODEL_ALIAS = "audit-primary"

#: The prompt version the verbalisation is recorded under. A prompt change
#: is a new version of this constant, so provenance can tell which wording
#: produced a stored verbalisation.
VERBALISATION_PROMPT_VERSION = "anomaly-verbalisation-v1"

#: Hard cap on the driver/number payload handed to the model, so one
#: pathological explanation cannot exhaust the call.
VERBALISATION_MAX_DRIVERS = 20
VERBALISATION_MAX_TEXT_CHARS = 20_000

_DRIVER_CITATION_RE = re.compile(r"\[driver:([A-Za-z0-9_]+)\]")

#: A money amount (``$2,321.70``) or a unit figure (``3.2σ``, ``9.9x``,
#: ``90%``, ``90th percentile``) — the numeric shapes an invented number
#: can arrive in. Same shapes as the caller-side check in ``apps/api``
#: (``risk/application/llm_verbalisation.py``), plus a Latin ``x`` multiple
#: (``9.9x``) alongside the ``×`` sign.
_MONEY_RE = re.compile(r"\$[\d,]+\.\d{2}")
_FIGURE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:σ|×|x|%|(?:st|nd|rd|th)\s+percentile)")


def _normalise_figure(figure: str) -> str:
    return figure.replace(",", "").replace(" ", "").lower()


def _allowed_numbers(
    *,
    summary: str,
    driver_lines: str,
    numbers: dict[str, object],
) -> tuple[set[str], set[str]]:
    """The money amounts and unit figures the engine actually produced,
    drawn from exactly what the model was handed — the summary, the
    driver lines, and the numbers dict — the only numbers a verbalisation
    may use."""
    corpus = " ".join(
        [
            summary,
            driver_lines,
            *(str(v) for v in numbers.values() if v is not None),
        ]
    )
    money = {_normalise_figure(m) for m in _MONEY_RE.findall(corpus)}
    figures = {_normalise_figure(f) for f in _FIGURE_RE.findall(corpus)}
    return money, figures


def _unsupported_numbers(
    text: str,
    *,
    allowed_money: set[str],
    allowed_figures: set[str],
) -> tuple[str, ...]:
    """The money amounts and unit figures in ``text`` that the engine never
    produced — an invented number is a defect, and a verbalisation that
    fails this check must never be stored or shown. Driver citations are
    stripped first, so a numeric driver id is never mistaken for a
    claimed figure."""
    checkable = _DRIVER_CITATION_RE.sub("", text)
    return tuple(
        sorted(
            {
                _normalise_figure(m)
                for m in _MONEY_RE.findall(checkable)
                if _normalise_figure(m) not in allowed_money
            }
            | {
                _normalise_figure(f)
                for f in _FIGURE_RE.findall(checkable)
                if _normalise_figure(f) not in allowed_figures
            }
        )
    )


_VERBALISATION_SYSTEM_PROMPT = (
    "You are a plain-language verbaliser for an internal-audit AI. You are "
    "given the factual drivers an audit engine produced for one flagged "
    "anomaly, and nothing else. Write 2-4 plain sentences explaining, in "
    "ordinary language, why the payment was flagged, using ONLY the drivers "
    "and numbers listed below. Cite every factual claim with its driver id "
    "as [driver:<id>]. Do not add any driver, number, date, amount, or fact "
    "that is not listed below. Do not hedge about the numbers and do not "
    "invent a business reason. If you cannot write the explanation from "
    "only these drivers, reply with exactly the single word ABSTAIN and "
    "nothing else."
)


@dataclass(frozen=True)
class VerbalisationDriver:
    """One engine-produced driver handed to the model, verbatim."""

    driver_id: str
    label: str
    text: str
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class AnomalyVerbalisation:
    """The outcome of one verbalisation attempt.

    ``text`` is set only when the model produced a valid verbalisation;
    an abstention carries ``text=None`` and the reason, so the caller can
    fall back to the deterministic verbalisation and record why. ``cost_usd``
    is ``None`` when the alias is unpriced in the gateway config — the cost
    is unknown, never silently zero.
    """

    text: str | None
    model_alias: str
    model_used: bool
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    abstained: bool = False
    abstention_reason: str | None = None
    cited_driver_ids: tuple[str, ...] = ()
    offending_driver_ids: tuple[str, ...] = ()
    offending_numbers: tuple[str, ...] = ()


def _price_cost(
    *,
    model_alias: str,
    input_tokens: int,
    output_tokens: int,
    prices_per_million: dict[str, tuple[float, float]] | None,
) -> float | None:
    """The call's cost in USD from the gateway pricing, or ``None`` when the
    alias that answered is unpriced — unknown cost, never a fabricated 0."""
    if not prices_per_million:
        return None
    prices = prices_per_million.get(model_alias)
    if prices is None:
        return None
    input_price, output_price = prices
    return round(
        input_tokens / 1_000_000 * input_price + output_tokens / 1_000_000 * output_price,
        6,
    )


class VerbaliseAnomalyExplanationService:
    """Serves the anomaly-explanation verbalisation contract through the
    governed router alias."""

    def __init__(
        self,
        *,
        llm_client: LlmClient,
        model_alias: str = VERBALISATION_MODEL_ALIAS,
        prompt_version: str = VERBALISATION_PROMPT_VERSION,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._llm = llm_client
        self._model_alias = model_alias
        self._prompt_version = prompt_version
        self._prices_per_million = prices_per_million

    def _abstention(
        self,
        *,
        reason: str,
        response: ModelResponse | None = None,
    ) -> AnomalyVerbalisation:
        return AnomalyVerbalisation(
            text=None,
            model_alias=(response.model if response is not None else self._model_alias),
            model_used=False,
            prompt_version=self._prompt_version,
            input_tokens=response.input_tokens if response is not None else 0,
            output_tokens=response.output_tokens if response is not None else 0,
            cost_usd=(
                _price_cost(
                    model_alias=response.model,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    prices_per_million=self._prices_per_million,
                )
                if response is not None
                else None
            ),
            abstained=True,
            abstention_reason=reason,
        )

    async def verbalise(
        self,
        *,
        engagement_id: str,
        anomaly_id: str,
        summary: str,
        drivers: list[VerbalisationDriver],
        numbers: dict[str, object],
    ) -> AnomalyVerbalisation:
        """Asks the model to verbalise the engine's drivers for one anomaly
        and validates the reply before returning it. A reply citing a driver
        the engine did not produce, a reply using a money amount or unit
        figure the engine never produced, an empty reply, or an ``ABSTAIN``
        reply is returned as an abstention with the reason — the caller
        falls back to the deterministic verbalisation."""
        allowed = {d.driver_id for d in drivers}
        if not drivers:
            return self._abstention(reason="no_drivers_to_verbalise")
        if len(drivers) > VERBALISATION_MAX_DRIVERS:
            return self._abstention(reason="too_many_drivers")
        driver_lines = "\n".join(
            f"- [driver:{d.driver_id}] {d.label}: {d.text}"
            + (f" (evidence: {d.evidence})" if d.evidence else "")
            for d in drivers[:VERBALISATION_MAX_DRIVERS]
        )
        user_content = (
            f"Anomaly {anomaly_id}.\n"
            f"Engine summary: {summary[:2000]}\n"
            f"Drivers:\n{driver_lines}\n"
            f"Numbers: {numbers}"
        )
        if len(user_content) > VERBALISATION_MAX_TEXT_CHARS:
            return self._abstention(reason="payload_too_large")
        response = await self._llm.complete(
            messages=[
                PromptMessage(role="system", content=_VERBALISATION_SYSTEM_PROMPT),
                PromptMessage(role="user", content=user_content),
            ],
            model=self._model_alias,
            max_tokens=1024,
            temperature=0.0,
        )
        text = response.text.strip()
        if not text or text == "ABSTAIN":
            return self._abstention(
                reason="model_abstained",
                response=response,
            )
        cited = tuple(dict.fromkeys(_DRIVER_CITATION_RE.findall(text)))
        offending = tuple(sorted({c for c in cited if c not in allowed}))
        if offending:
            logger.warning(
                "verbalisation_rejected",
                engagement_id=engagement_id,
                anomaly_id=anomaly_id,
                offending_driver_ids=list(offending),
            )
            return AnomalyVerbalisation(
                text=None,
                model_alias=response.model,
                model_used=False,
                prompt_version=self._prompt_version,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cost_usd=_price_cost(
                    model_alias=response.model,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    prices_per_million=self._prices_per_million,
                ),
                abstained=True,
                abstention_reason=("unsupported_driver_citation:" + ",".join(offending)),
                cited_driver_ids=cited,
                offending_driver_ids=offending,
            )
        allowed_money, allowed_figures = _allowed_numbers(
            summary=summary,
            driver_lines=driver_lines,
            numbers=numbers,
        )
        offending_numbers = _unsupported_numbers(
            text,
            allowed_money=allowed_money,
            allowed_figures=allowed_figures,
        )
        if offending_numbers:
            logger.warning(
                "verbalisation_rejected",
                engagement_id=engagement_id,
                anomaly_id=anomaly_id,
                offending_numbers=list(offending_numbers),
            )
            return AnomalyVerbalisation(
                text=None,
                model_alias=response.model,
                model_used=False,
                prompt_version=self._prompt_version,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cost_usd=_price_cost(
                    model_alias=response.model,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    prices_per_million=self._prices_per_million,
                ),
                abstained=True,
                abstention_reason=("unsupported_number:" + ",".join(offending_numbers)),
                cited_driver_ids=cited,
                offending_numbers=offending_numbers,
            )
        return AnomalyVerbalisation(
            text=text,
            model_alias=response.model,
            model_used=True,
            prompt_version=self._prompt_version,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cost_usd=_price_cost(
                model_alias=response.model,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                prices_per_million=self._prices_per_million,
            ),
            cited_driver_ids=cited,
        )
