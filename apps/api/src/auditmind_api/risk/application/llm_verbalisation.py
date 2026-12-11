"""LLM verbalisation of anomaly explanations (Wave B) — the apps/api side.

The deterministic engine (``anomaly_explanations.build_anomaly_explanation``)
produces the score and the factual drivers; the LLM only *verbalises* them.
This module is the gateway leg that asks the agent-orchestrator to do that
verbalising, and the gate that checks the reply before anything is shown:

* :func:`validate_verbalisation_numbers` enforces that every number in the
  reply comes from the engine output — money amounts and unit figures
  (``σ``, ``×``, ``%``, percentiles) must appear verbatim in the drivers,
  summary, numbers, or cost-of-waiting figure the engine produced. A number
  the engine never produced is an invented fact, and the verbalisation is
  rejected exactly like a cited-but-unproduced driver
  (``validate_verbalisation`` in ``anomaly_explanations``).
* :class:`GatewayAnomalyVerbaliser` POSTs the drivers to the orchestrator's
  ``POST /v1/verbalise/anomaly-explanation`` (the Wave 1 router alias
  ``audit-primary``), through the caller's own bearer token, and returns a
  :class:`VerbalisationOutcome`. Any failure — no gateway wired, gateway
  unreachable, unexpected payload, invalid citations, invented numbers,
  or the model abstaining — is returned as an abstention with the reason,
  never raised and never shown as text: the caller falls back to the
  deterministic verbalisation, which is always available.

Config-driven, no-fake behaviour, the Wave 7 vision-reader pattern: no API
keys exist here and no live call has been made against the orchestrator
verbalisation endpoint yet, so with no gateway URL the outcome is
``not_configured`` and the explanation stays deterministic. The model,
cost, and prompt version that produced a shown verbalisation are recorded
in the provenance the response carries and in the audit trail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from auditmind_api.risk.application.anomaly_explanations import (
    validate_verbalisation,
)
from auditmind_api.risk.domain.entities import AnomalyExplanation

#: The governed router alias that verbalises anomaly explanations.
VERBALISATION_MODEL_ALIAS = "audit-primary"

#: The prompt version the verbalisation is recorded under — the same
#: constant the orchestrator service carries, so provenance agrees on both
#: sides of the gateway call.
VERBALISATION_PROMPT_VERSION = "anomaly-verbalisation-v1"

_VERBALISE_ENDPOINT_PATH = "/v1/verbalise/anomaly-explanation"

#: A money amount (``$2,321.70``) or a unit figure (``3.2σ``, ``5×``,
#: ``90%``, ``90th percentile``) — the numeric shapes an invented number
#: can arrive in. Plain integers (``2 payments``) are not checked: they
#: are too noisy to attribute, and the amounts that change an audit
#: decision are the money and unit figures.
_MONEY_RE = re.compile(r"\$[\d,]+\.\d{2}")
_FIGURE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:σ|×|%|(?:st|nd|rd|th)\s+percentile)")


def _normalise_figure(figure: str) -> str:
    return figure.replace(",", "").replace(" ", "").lower()


def _allowed_figures(explanation: AnomalyExplanation) -> tuple[set[str], set[str]]:
    """The money amounts and unit figures the engine actually produced,
    drawn from the drivers, the summary, the numbers, and the
    cost-of-waiting figure — the only numbers a verbalisation may use."""
    corpus = " ".join(
        [
            explanation.summary,
            *(d.text for d in explanation.drivers),
            *(str(v) for v in explanation.numbers.values() if v is not None),
            *(str(v) for v in explanation.cost_of_waiting.values() if v is not None),
        ]
    )
    money = {_normalise_figure(m) for m in _MONEY_RE.findall(corpus)}
    figures = {_normalise_figure(f) for f in _FIGURE_RE.findall(corpus)}
    return money, figures


def validate_verbalisation_numbers(
    text: str, explanation: AnomalyExplanation
) -> tuple[bool, tuple[str, ...]]:
    """Checks a verbalisation's numbers against the engine output. Returns
    ``(True, ())`` when every money amount and unit figure in ``text``
    appears in the engine's drivers/summary/numbers, else ``(False,
    offending)`` — an invented number is a defect, and a verbalisation
    that fails this check must never be stored or shown."""
    allowed_money, allowed_figures = _allowed_figures(explanation)
    offending = sorted(
        {
            _normalise_figure(m)
            for m in _MONEY_RE.findall(text)
            if _normalise_figure(m) not in allowed_money
        }
        | {
            _normalise_figure(f)
            for f in _FIGURE_RE.findall(text)
            if _normalise_figure(f) not in allowed_figures
        }
    )
    return (not offending, tuple(offending))


@dataclass(frozen=True)
class VerbalisationOutcome:
    """The outcome of one LLM verbalisation attempt.

    ``text`` is set only when the model produced a valid verbalisation;
    an abstention carries ``text=None`` and the reason, so the caller falls
    back to the deterministic verbalisation and records why. ``cost_usd``
    is ``None`` when the alias is unpriced — unknown cost, never zero.
    """

    text: str | None
    model_alias: str
    model_used: bool
    prompt_version: str
    cost_usd: float | None = None
    abstained: bool = False
    abstention_reason: str | None = None
    offending_driver_ids: tuple[str, ...] = ()
    offending_numbers: tuple[str, ...] = ()


class GatewayAnomalyVerbaliser:
    """Config-driven gateway leg for LLM verbalisations. ``gateway_url`` is
    ``AUDITMIND_ANOMALY_VERBALISATION_GATEWAY_URL`` (empty in this
    environment); ``model_alias`` is the Wave 1 alias to ask for
    (``audit-primary``). ``http_client`` is injectable for tests (httpx
    ``MockTransport``), the Xero-connector pattern. The caller's own
    bearer token is forwarded so the orchestrator endpoint can validate it
    exactly as it would for any other caller."""

    def __init__(
        self,
        *,
        gateway_url: str = "",
        model_alias: str = VERBALISATION_MODEL_ALIAS,
        http_client: httpx.AsyncClient | None = None,
        bearer_token: str | None = None,
    ) -> None:
        self._gateway_url = gateway_url.rstrip("/")
        self._model_alias = model_alias
        self._http_client = http_client
        self._bearer_token = bearer_token

    def _abstention(self, *, reason: str, model_alias: str | None = None) -> VerbalisationOutcome:
        return VerbalisationOutcome(
            text=None,
            model_alias=model_alias or self._model_alias,
            model_used=False,
            prompt_version=VERBALISATION_PROMPT_VERSION,
            abstained=True,
            abstention_reason=reason,
        )

    async def verbalise(
        self, *, engagement_id: str, explanation: AnomalyExplanation
    ) -> VerbalisationOutcome:
        """Asks the orchestrator to verbalise the engine's drivers for one
        anomaly and validates the reply (driver citations, then numbers)
        before returning it. Every failure mode is an abstention with the
        reason — the deterministic verbalisation is the fallback."""
        if not self._gateway_url:
            return self._abstention(
                reason=(
                    "not_configured: set "
                    "AUDITMIND_ANOMALY_VERBALISATION_GATEWAY_URL to the "
                    "agent-orchestrator verbalisation endpoint to enable it. "
                    "No model was called; this is not a verbalisation."
                )
            )
        client = self._http_client or httpx.AsyncClient(timeout=60.0)
        payload = {
            "engagement_id": engagement_id,
            "anomaly_id": explanation.anomaly_id,
            "summary": explanation.summary,
            "drivers": [
                {
                    "driver_id": d.driver_id,
                    "label": d.label,
                    "text": d.text,
                    "evidence": dict(d.evidence),
                }
                for d in explanation.drivers
            ],
            "numbers": dict(explanation.numbers),
        }
        try:
            response = await client.post(
                f"{self._gateway_url}{_VERBALISE_ENDPOINT_PATH}",
                json=payload,
                headers=(
                    {"Authorization": f"Bearer {self._bearer_token}"}
                    if self._bearer_token is not None
                    else None
                ),
            )
        except httpx.HTTPError as exc:
            return self._abstention(
                reason=f"unavailable: verbalisation gateway could not be reached: {exc}"
            )
        if response.status_code != 200:
            return self._abstention(
                reason=(
                    "unavailable: verbalisation gateway answered HTTP "
                    f"{response.status_code} — the verbalisation did not run. "
                    "No model output is recorded here."
                )
            )
        try:
            data = response.json()
            text = data.get("text")
            serving_alias = str(data.get("model_alias") or self._model_alias)
            prompt_version = str(data.get("prompt_version") or VERBALISATION_PROMPT_VERSION)
            cost_usd = data.get("cost_usd")
        except (ValueError, AttributeError, TypeError):
            return self._abstention(
                reason=(
                    "unavailable: verbalisation gateway answered with an "
                    "unexpected response. No model output is recorded here."
                )
            )
        if data.get("abstained") is True or text is None:
            return self._abstention(
                reason=str(data.get("abstention_reason") or "model_abstained"),
                model_alias=serving_alias,
            )
        text = str(text)
        allowed_driver_ids = {d.driver_id for d in explanation.drivers}
        valid_citations, offending_drivers = validate_verbalisation(text, allowed_driver_ids)
        if not valid_citations:
            return VerbalisationOutcome(
                text=None,
                model_alias=serving_alias,
                model_used=False,
                prompt_version=prompt_version,
                abstained=True,
                abstention_reason=("unsupported_driver_citation:" + ",".join(offending_drivers)),
                offending_driver_ids=offending_drivers,
            )
        valid_numbers, offending_numbers = validate_verbalisation_numbers(text, explanation)
        if not valid_numbers:
            return VerbalisationOutcome(
                text=None,
                model_alias=serving_alias,
                model_used=False,
                prompt_version=prompt_version,
                abstained=True,
                abstention_reason=("unsupported_number:" + ",".join(offending_numbers)),
                offending_numbers=offending_numbers,
            )
        return VerbalisationOutcome(
            text=text,
            model_alias=serving_alias,
            model_used=True,
            prompt_version=prompt_version,
            cost_usd=float(cost_usd) if cost_usd is not None else None,
        )
