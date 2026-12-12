"""Wave B unit tests — LLM verbalisation of anomaly explanations (apps/api).

Pure application + gateway-leg tests, no database, no network, no live LLM:
the gateway leg is exercised through an httpx ``MockTransport``, the
service through fake repositories.

The core property under test is the same faithfulness rule Wave 8 states:
the LLM may only verbalise drivers/numbers the deterministic engine
produced. An invented driver is rejected (``validate_verbalisation``),
an invented number is rejected (``validate_verbalisation_numbers``), and
every failure mode abstains with a reason — the deterministic verbalisation
stays the fallback, never a fabricated sentence.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from auditmind_api.risk.application.llm_verbalisation import (
    GatewayAnomalyVerbaliser,
    VerbalisationOutcome,
    validate_verbalisation_numbers,
)
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    AnomalyExplanation,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    ExplanationDriver,
    VerbalisationSettings,
)
from tests.unit.test_risk_service import (
    FakeAnomalyRepository,
    FakeAuditTrailRecorder,
    FakeRiskScoreRepository,
    FakeTransactionRepository,
    FakeVendorCentralitySource,
)


def _explanation() -> AnomalyExplanation:
    return AnomalyExplanation(
        anomaly_id="anom-1",
        engagement_id="eng-1",
        anomaly_type=AnomalyType.DUPLICATE_PAYMENT,
        severity=AnomalySeverity.HIGH,
        status=AnomalyStatus.OPEN,
        transaction_id="txn-1",
        summary="This $2,321.70 payment to Acme was flagged (duplicate_payment, high).",
        drivers=(
            ExplanationDriver(
                driver_id="duplicate_match",
                label="Duplicate payment",
                text=(
                    "matches an earlier payment of $2,321.70 to the same " "vendor, 2 day(s) apart"
                ),
                evidence={"amount": "2321.70", "days_apart": 2},
            ),
            ExplanationDriver(
                driver_id="vendor_amount_zscore",
                label="Amount vs vendor mean",
                text=("amount $2,321.70 is 3.2σ above Acme's mean of $410.00 " "(n=12)"),
                evidence={"z_score": 3.2},
            ),
        ),
        numbers={
            "amount": "2321.70",
            "vendor_mean": "410.00",
            "z_score": 3.2,
            "multiple_vs_vendor_median": 5.7,
        },
        source_links=(),
        counter_evidence=("Show the two payments settle different invoices.",),
        confidence="high",
        confidence_note="Confidence is high.",
        cost_of_waiting={
            "months_undetected": 3,
            "cost_of_waiting_usd": "29700",
            "basis": "ACFE 2024 benchmark.",
        },
        generated_at=datetime.now(UTC),
    )


# ------------------------------------------------------- number validation


def test_numbers_from_the_engine_pass() -> None:
    ok, offending = validate_verbalisation_numbers(
        "This $2,321.70 payment sits 3.2σ above the vendor mean "
        "[driver:vendor_amount_zscore] and matches an earlier payment "
        "[driver:duplicate_match].",
        _explanation(),
    )
    assert ok is True
    assert offending == ()


def test_an_invented_money_amount_is_rejected() -> None:
    ok, offending = validate_verbalisation_numbers(
        "This $9,999.99 payment was flagged [driver:duplicate_match].",
        _explanation(),
    )
    assert ok is False
    assert offending == ("$9999.99",)


def test_an_invented_figure_is_rejected() -> None:
    ok, offending = validate_verbalisation_numbers(
        "This payment sits 9.9σ above the mean [driver:vendor_amount_zscore].",
        _explanation(),
    )
    assert ok is False
    assert offending == ("9.9σ",)


def test_text_with_no_numbers_passes() -> None:
    ok, _ = validate_verbalisation_numbers(
        "This payment was flagged. [driver:duplicate_match]",
        _explanation(),
    )
    assert ok is True


# ------------------------------------------------------------ gateway leg


def _mock_gateway(payload: dict[str, object]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/verbalise/anomaly-explanation"
        assert request.headers["Authorization"] == "Bearer token-1"
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def _verbaliser(payload: dict[str, object]) -> GatewayAnomalyVerbaliser:
    return GatewayAnomalyVerbaliser(
        gateway_url="https://agent.example",
        http_client=httpx.AsyncClient(transport=_mock_gateway(payload)),
        bearer_token="token-1",
    )


async def test_gateway_valid_verbalisation_is_returned_with_provenance() -> None:
    verbaliser = _verbaliser(
        {
            "text": (
                "This $2,321.70 payment was flagged because it matches an "
                "earlier payment [driver:duplicate_match] and sits 3.2σ "
                "above the vendor mean [driver:vendor_amount_zscore]."
            ),
            "model_alias": "audit-primary",
            "model_used": True,
            "prompt_version": "anomaly-verbalisation-v1",
            "cost_usd": 0.001,
            "abstained": False,
            "abstention_reason": None,
        }
    )
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.model_used is True
    assert outcome.abstained is False
    assert outcome.text is not None and "[driver:duplicate_match]" in outcome.text
    assert outcome.model_alias == "audit-primary"
    assert outcome.prompt_version == "anomaly-verbalisation-v1"
    assert outcome.cost_usd == pytest.approx(0.001)


async def test_gateway_invented_driver_is_rejected() -> None:
    verbaliser = _verbaliser(
        {
            "text": (
                "This payment was flagged because the vendor is a shell "
                "company [driver:shell_company]."
            ),
            "model_alias": "audit-primary",
            "model_used": True,
            "prompt_version": "anomaly-verbalisation-v1",
            "cost_usd": None,
            "abstained": False,
            "abstention_reason": None,
        }
    )
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.text is None
    assert outcome.model_used is False
    assert outcome.abstained is True
    assert outcome.abstention_reason == "unsupported_driver_citation:shell_company"
    assert outcome.offending_driver_ids == ("shell_company",)


async def test_gateway_invented_number_is_rejected() -> None:
    verbaliser = _verbaliser(
        {
            "text": (
                "This $2,321.70 payment is 9.9σ above the mean " "[driver:vendor_amount_zscore]."
            ),
            "model_alias": "audit-primary",
            "model_used": True,
            "prompt_version": "anomaly-verbalisation-v1",
            "cost_usd": None,
            "abstained": False,
            "abstention_reason": None,
        }
    )
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.text is None
    assert outcome.abstained is True
    assert outcome.abstention_reason == "unsupported_number:9.9σ"
    assert outcome.offending_numbers == ("9.9σ",)


async def test_gateway_model_abstention_is_returned_not_raised() -> None:
    verbaliser = _verbaliser(
        {
            "text": None,
            "model_alias": "audit-primary",
            "model_used": False,
            "prompt_version": "anomaly-verbalisation-v1",
            "cost_usd": None,
            "abstained": True,
            "abstention_reason": "model_abstained",
        }
    )
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.text is None
    assert outcome.abstained is True
    assert outcome.abstention_reason == "model_abstained"


async def test_gateway_not_configured_abstains() -> None:
    verbaliser = GatewayAnomalyVerbaliser(gateway_url="")
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.text is None
    assert outcome.abstained is True
    assert outcome.abstention_reason is not None
    assert outcome.abstention_reason.startswith("not_configured")


async def test_gateway_error_abstains() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "unavailable"})

    verbaliser = GatewayAnomalyVerbaliser(
        gateway_url="https://agent.example",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    outcome = await verbaliser.verbalise(engagement_id="eng-1", explanation=_explanation())
    assert outcome.text is None
    assert outcome.abstained is True
    assert outcome.abstention_reason is not None
    assert outcome.abstention_reason.startswith("unavailable")


# ------------------------------------------------------- service + toggle


class FakeVerbalisationSettingsRepository:
    def __init__(self, enabled: bool = False) -> None:
        self._settings = VerbalisationSettings(
            engagement_id="eng-1", llm_verbalisation_enabled=enabled
        )

    async def get(self, engagement_id: str) -> VerbalisationSettings | None:
        return self._settings if engagement_id == "eng-1" else None

    async def upsert(
        self,
        *,
        engagement_id: str,
        llm_verbalisation_enabled: bool,
        enabled_by: str,
    ) -> VerbalisationSettings:
        self._settings = VerbalisationSettings(
            engagement_id=engagement_id,
            llm_verbalisation_enabled=llm_verbalisation_enabled,
            enabled_by=enabled_by,
            enabled_at=datetime.now(UTC),
            eval_pending=True,
        )
        return self._settings


class FakeAnomalyVerbaliser:
    def __init__(self, outcome: VerbalisationOutcome) -> None:
        self.outcome = outcome
        self.calls = 0

    async def verbalise(
        self, *, engagement_id: str, explanation: AnomalyExplanation
    ) -> VerbalisationOutcome:
        self.calls += 1
        return self.outcome


def _make_service(
    *,
    enabled: bool = False,
    verbaliser: FakeAnomalyVerbaliser | None = None,
    audit: FakeAuditTrailRecorder | None = None,
) -> tuple[RiskService, FakeAuditTrailRecorder]:
    audit = audit or FakeAuditTrailRecorder()
    service = RiskService(
        transaction_repository=FakeTransactionRepository(),
        anomaly_repository=FakeAnomalyRepository(),
        audit_recorder=audit,
        risk_score_repository=FakeRiskScoreRepository(),
        vendor_centrality_source=FakeVendorCentralitySource(),
        verbalisation_settings_repository=FakeVerbalisationSettingsRepository(enabled=enabled),
        anomaly_verbaliser=verbaliser,  # type: ignore[arg-type]
    )
    return service, audit


async def test_toggle_defaults_off_and_no_model_is_called() -> None:
    verbaliser = FakeAnomalyVerbaliser(
        VerbalisationOutcome(
            text="Model text.",
            model_alias="audit-primary",
            model_used=True,
            prompt_version="anomaly-verbalisation-v1",
        )
    )
    service, audit = _make_service(enabled=False, verbaliser=verbaliser)
    settings = await service.get_verbalisation_settings("eng-1")
    assert settings.llm_verbalisation_enabled is False

    result = await service.llm_verbalisation(
        _explanation(), engagement_id="eng-1", actor_id="user-1"
    )
    assert result["used"] is False
    assert result["text"] is None
    assert result["abstention_reason"] == "llm_verbalisation_disabled"
    assert result["fallback_used"] is True
    assert verbaliser.calls == 0
    assert audit.events == []


async def test_toggle_on_uses_the_model_and_records_provenance() -> None:
    verbaliser = FakeAnomalyVerbaliser(
        VerbalisationOutcome(
            text="Model text [driver:duplicate_match].",
            model_alias="audit-primary",
            model_used=True,
            prompt_version="anomaly-verbalisation-v1",
            cost_usd=0.001,
        )
    )
    service, audit = _make_service(enabled=True, verbaliser=verbaliser)
    result = await service.llm_verbalisation(
        _explanation(), engagement_id="eng-1", actor_id="user-1"
    )
    assert result["used"] is True
    assert result["text"] == "Model text [driver:duplicate_match]."
    assert result["model_alias"] == "audit-primary"
    assert result["prompt_version"] == "anomaly-verbalisation-v1"
    assert result["cost_usd"] == pytest.approx(0.001)
    assert result["fallback_used"] is False
    assert verbaliser.calls == 1
    assert [e["action"] for e in audit.events] == ["risk.anomaly_verbalisation_used"]
    assert audit.events[0]["after_state"] == {
        "model_alias": "audit-primary",
        "prompt_version": "anomaly-verbalisation-v1",
        "cost_usd": 0.001,
    }


async def test_toggle_on_abstention_falls_back_and_is_recorded() -> None:
    verbaliser = FakeAnomalyVerbaliser(
        VerbalisationOutcome(
            text=None,
            model_alias="audit-primary",
            model_used=False,
            prompt_version="anomaly-verbalisation-v1",
            abstained=True,
            abstention_reason="unsupported_driver_citation:shell_company",
            offending_driver_ids=("shell_company",),
        )
    )
    service, audit = _make_service(enabled=True, verbaliser=verbaliser)
    result = await service.llm_verbalisation(
        _explanation(), engagement_id="eng-1", actor_id="user-1"
    )
    assert result["used"] is False
    assert result["text"] is None
    assert result["abstained"] is True
    assert result["abstention_reason"] == "unsupported_driver_citation:shell_company"
    assert result["fallback_used"] is True
    assert [e["action"] for e in audit.events] == ["risk.anomaly_verbalisation_abstained"]


async def test_enabling_the_toggle_flags_eval_pending() -> None:
    service, audit = _make_service(enabled=False)
    settings = await service.set_verbalisation_settings("eng-1", enabled=True, enabled_by="user-1")
    assert settings.llm_verbalisation_enabled is True
    assert settings.eval_pending is True
    assert settings.enabled_by == "user-1"
    assert [e["action"] for e in audit.events] == ["risk.verbalisation_settings_changed"]
    assert audit.events[0]["after_state"] == {
        "llm_verbalisation_enabled": True,
        "eval_pending": True,
    }
    # And the new setting is what the next read sees.
    stored = await service.get_verbalisation_settings("eng-1")
    assert stored.llm_verbalisation_enabled is True
    assert stored.eval_pending is True


async def test_toggle_on_without_a_verbaliser_abstains_as_not_configured() -> None:
    service, audit = _make_service(enabled=True, verbaliser=None)
    result = await service.llm_verbalisation(
        _explanation(), engagement_id="eng-1", actor_id="user-1"
    )
    assert result["used"] is False
    assert result["abstained"] is True
    assert str(result["abstention_reason"]).startswith("not_configured")
    assert [e["action"] for e in audit.events] == ["risk.anomaly_verbalisation_abstained"]
