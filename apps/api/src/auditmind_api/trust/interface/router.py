"""HTTP routes for the Trust Pack context (Wave 4).

Two surfaces share one service:

* **Trust Centre routes** (``/v1/trust/...``) — firm-level, not tied to one
  engagement. Reads need engagement membership somewhere (``require_trust_member``);
  edits need the Admin engagement role on some engagement
  (``require_trust_admin``). Global admin acts are audit-logged against the
  acting admin's engagement — the trail is engagement-scoped, so there is no
  other honest anchor (see the service's module docstring).
* **Engagement routes** (``/v1/engagements/{id}/trust/...``) — the published
  eval reports and the per-engagement disclosure. Reads need
  ``CAN_READ_FINDINGS``; publishing a report needs ``CAN_APPROVE_REPORTS``
  (Compliance Manager / CAE), the same gate as approving a report.
* **Readiness tracker routes** (``/v1/trust/soc2-type-ii-readiness``,
  Wave E) — the eight steps to Type II. Reads need membership somewhere;
  edits need Admin or Compliance Manager (``require_trust_editor``).

Honesty rules enforced here, not just documented: the checklist never
claims SOC 2 Type II (the clock row is ``not_started`` until a window
really starts); a report request never implies a report exists (fulfilment
is refused while none does); an eval report publishes only measured
numbers (no runs, no publication); model-card prices are labelled INDEX.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from auditmind_api.identity.domain.entities import EngagementMembership
from auditmind_api.identity.interface.dependencies import require_engagement_member
from auditmind_api.shared.roles import CAN_APPROVE_REPORTS, CAN_READ_FINDINGS
from auditmind_api.trust.application.services import TrustService
from auditmind_api.trust.domain.entities import (
    EvalReport,
    ModelCard,
    ReportRequest,
    Soc2Control,
    SubProcessor,
    TypeIiReadinessStep,
)
from auditmind_api.trust.interface.dependencies import (
    TrustActor,
    get_trust_service,
    require_trust_admin,
    require_trust_editor,
    require_trust_member,
)
from auditmind_api.trust.interface.schemas import (
    CreateReportRequestBody,
    PublishEvalReportBody,
    UpdateControlBody,
    UpdateReadinessStepBody,
    UpdateReportRequestBody,
)

router = APIRouter(tags=["trust-pack"])


def _control_response(control: Soc2Control) -> dict[str, object]:
    return {
        "id": control.id,
        "criterion": control.criterion,
        "control_code": control.control_code,
        "title": control.title,
        "description": control.description,
        "status": control.status.value,
        "evidence": control.evidence,
        "evidence_link": control.evidence_link,
        "notes": control.notes,
        "observation_started_at": (
            control.observation_started_at.isoformat() if control.observation_started_at else None
        ),
        "observation_ends_at": (
            control.observation_ends_at.isoformat() if control.observation_ends_at else None
        ),
        "updated_by": control.updated_by,
        "updated_at": control.updated_at.isoformat() if control.updated_at else None,
    }


def _readiness_step_response(step: TypeIiReadinessStep) -> dict[str, object]:
    return {
        "id": step.id,
        "step_code": step.step_code,
        "title": step.title,
        "description": step.description,
        "status": step.status.value,
        "owner": step.owner,
        "started_at": step.started_at.isoformat() if step.started_at else None,
        "completed_at": (step.completed_at.isoformat() if step.completed_at else None),
        "evidence_link": step.evidence_link,
        "notes": step.notes,
        "report_reference": step.report_reference,
        "observation_months": step.observation_months,
        "updated_by": step.updated_by,
        "updated_at": step.updated_at.isoformat() if step.updated_at else None,
    }


def _processor_response(processor: SubProcessor) -> dict[str, object]:
    return {
        "id": processor.id,
        "provider": processor.provider,
        "purpose": processor.purpose,
        "data_handled": processor.data_handled,
        "trains_on_customer_data": processor.trains_on_customer_data,
        "retention": processor.retention,
        "residency": processor.residency,
        "notes": processor.notes,
    }


def _card_response(card: ModelCard) -> dict[str, object]:
    return {
        "alias": card.alias,
        "vendor_model_id": card.vendor_model_id,
        "provider": card.provider,
        "role": card.role,
        "status": card.status,
        "residency": card.residency,
        "residency_note": card.residency_note,
        "intended_use": card.intended_use,
        "known_limits": card.known_limits,
        "data_handling": card.data_handling,
        "eval_scores": card.eval_scores,
        "eval_run_id": card.eval_run_id,
        "index_pricing": card.index_pricing,
        "pricing_source": card.pricing_source,
        "pricing_basis": card.pricing_basis,
        "approver": card.approver,
        "deployed_at": card.deployed_at.isoformat() if card.deployed_at else None,
    }


def _request_response(request: ReportRequest) -> dict[str, object]:
    return {
        "id": request.id,
        "requester_name": request.requester_name,
        "requester_email": request.requester_email,
        "organisation": request.organisation,
        "status": request.status.value,
        "requested_by": request.requested_by,
        "notes": request.notes,
        "requested_at": request.requested_at.isoformat() if request.requested_at else None,
        "fulfilled_at": request.fulfilled_at.isoformat() if request.fulfilled_at else None,
    }


def _eval_report_response(report: EvalReport) -> dict[str, object]:
    return {
        "id": report.id,
        "engagement_id": report.engagement_id,
        "period": report.period,
        "method": report.method,
        "golden_set": report.golden_set,
        "known_limits": report.known_limits,
        "per_model": [
            {
                "model_alias": row.model_alias,
                "run_id": row.run_id,
                "run_at": row.run_at.isoformat() if row.run_at else None,
                "case_count": row.case_count,
                "pass_count": row.pass_count,
                "citation_precision": row.citation_precision,
                "citation_recall": row.citation_recall,
                "abstention_rate": row.abstention_rate,
                "canary_cases": row.canary_cases,
                "false_positive_rate": row.false_positive_rate,
                "cost_per_task_usd": row.cost_per_task_usd,
                "latency_p50_ms": row.latency_p50_ms,
                "latency_p95_ms": row.latency_p95_ms,
            }
            for row in report.per_model
        ],
        "published_by": report.published_by,
        "status": report.status.value,
        "published_at": report.published_at.isoformat() if report.published_at else None,
    }


@router.get("/v1/trust/soc2-checklist")
async def get_soc2_checklist(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The SOC 2 readiness checklist with the Type II clock. The clock row
    is ``not_started`` until an observation window really starts — the
    checklist tracks the clock, it never claims Type II."""
    checklist = await service.get_checklist()
    controls = checklist["controls"]
    assert isinstance(controls, list)
    return {
        "controls": [_control_response(c) for c in controls],
        "type_ii": checklist["type_ii"],
    }


@router.patch("/v1/trust/soc2-checklist/{control_id}")
async def update_soc2_control(
    control_id: str,
    body: UpdateControlBody,
    actor: TrustActor = Depends(require_trust_admin),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Admin-only: move one control's status. The change is written to the
    hash-chained audit trail, anchored to the acting admin's engagement."""
    updated = await service.update_control(
        control_id,
        status=body.status,
        actor_id=actor.user.id,
        anchor_engagement_id=actor.anchor_engagement_id,
    )
    return _control_response(updated)


@router.get("/v1/trust/soc2-type-ii-readiness")
async def get_readiness_tracker(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The SOC 2 Type II readiness tracker: the eight steps from auditor
    selection to the Type II report, the headline status, the live
    per-control evidence coverage, and the Type II position. ``certified``
    is true only when the auditor's Type II report is recorded — the
    tracker records the work, it never grants the badge."""
    tracker = await service.get_readiness_tracker()
    steps = tracker["steps"]
    assert isinstance(steps, list)
    return {
        "steps": [_readiness_step_response(s) for s in steps],
        "overall_status": tracker["overall_status"],
        "evidence_coverage": tracker["evidence_coverage"],
        "type_ii": tracker["type_ii"],
    }


@router.patch("/v1/trust/soc2-type-ii-readiness/{step_code}")
async def update_readiness_step(
    step_code: str,
    body: UpdateReadinessStepBody,
    actor: TrustActor = Depends(require_trust_editor),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Admin / Compliance Manager only: move one readiness step, record
    its owner, dates, evidence link or report reference. The service
    enforces the order and the per-step evidence rules — in particular
    the Type II report step cannot complete without the auditor's report
    reference — and the change is written to the hash-chained audit
    trail, anchored to the acting editor's engagement."""
    updated = await service.update_readiness_step(
        step_code,
        status=body.status,
        owner=body.owner,
        evidence_link=body.evidence_link,
        notes=body.notes,
        report_reference=body.report_reference,
        started_at=body.started_at,
        completed_at=body.completed_at,
        observation_months=body.observation_months,
        actor_id=actor.user.id,
        anchor_engagement_id=actor.anchor_engagement_id,
    )
    return _readiness_step_response(updated)


@router.get("/v1/trust/sub-processors")
async def list_sub_processors(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Every sub-processor that receives customer data, with training,
    retention and residency stated. The signed DPA governs each entry."""
    result = await service.list_sub_processors()
    processors = result["sub_processors"]
    assert isinstance(processors, list)
    return {
        "sub_processors": [_processor_response(p) for p in processors],
        "basis_note": result["basis_note"],
        "isolation": result["isolation"],
    }


@router.get("/v1/trust/model-cards")
async def list_model_cards(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> list[dict[str, object]]:
    """One generated card per model in the Wave 1 registry: intended use,
    measured eval scores, known limits, data handling and residency. Prices
    are INDEX data, labelled as such. A model with no measured eval run
    reports no scores — never a hand-written claim."""
    return [_card_response(card) for card in await service.get_model_cards()]


@router.get("/v1/trust/constitution")
async def get_constitution(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The active Audit Constitution, published to buyers: the principles
    every investigation is held to, the full text, and the enforcement
    points. Read from the agent service's ``agent.constitution_versions``
    — the single source of truth — so a promoted version appears here
    with no second edit. 404 while no version has been promoted yet."""
    publication = await service.get_constitution()
    return {
        "id": publication.id,
        "version": publication.version,
        "title": publication.title,
        "content": publication.content,
        "principles": list(publication.principles),
        "enforced_by": list(publication.enforced_by),
        "published_at": (
            publication.published_at.isoformat() if publication.published_at else None
        ),
    }


@router.get("/v1/trust/disclosures/automated-decisions")
async def get_automated_decisions_disclosure(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The Privacy Act automated-decision disclosure (APP 1.7–1.9, effective
    10 December 2026): the types of automated decisions AuditMind AI makes
    and the kinds of personal information they use."""
    return service.get_automated_decisions_disclosure()


@router.get("/v1/trust/disclosures/reliance-note")
async def get_reliance_note(
    _actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The ISA 240 (Revised) / ASA 240 reliance note — what an auditor can
    rely on, and what the tool cannot do. Effective for periods beginning
    on or after 15 December 2026."""
    return service.get_reliance_note()


@router.post("/v1/trust/report-requests", status_code=201)
async def create_report_request(
    body: CreateReportRequestBody,
    actor: TrustActor = Depends(require_trust_member),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Records a request for the SOC 2 report under NDA. Recording is all
    this does — no report exists to send until a Type II observation
    completes, and fulfilment is refused while none does."""
    created = await service.request_report(
        requester_name=body.requester_name,
        requester_email=body.requester_email,
        organisation=body.organisation,
        actor_id=actor.user.id,
        anchor_engagement_id=actor.anchor_engagement_id,
    )
    return _request_response(created)


@router.get("/v1/trust/report-requests")
async def list_report_requests(
    _actor: TrustActor = Depends(require_trust_admin),
    service: TrustService = Depends(get_trust_service),
) -> list[dict[str, object]]:
    """Admin-only: the recorded SOC 2 report requests."""
    return [_request_response(r) for r in await service.list_report_requests()]


@router.patch("/v1/trust/report-requests/{request_id}")
async def update_report_request(
    request_id: str,
    body: UpdateReportRequestBody,
    actor: TrustActor = Depends(require_trust_admin),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Admin-only: move a report request (requested → under_nda → fulfilled,
    or declined). Fulfilment is refused while no Type II report exists."""
    updated = await service.update_report_request(
        request_id,
        status=body.status,
        actor_id=actor.user.id,
        anchor_engagement_id=actor.anchor_engagement_id,
    )
    return _request_response(updated)


@router.get("/v1/engagements/{engagement_id}/trust/eval-reports")
async def list_eval_reports(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: TrustService = Depends(get_trust_service),
) -> list[dict[str, object]]:
    """The engagement's published quarterly eval reports, newest first."""
    return [
        _eval_report_response(r)
        for r in await service.list_eval_reports(engagement_id=membership.engagement_id)
    ]


@router.post("/v1/engagements/{engagement_id}/trust/eval-reports", status_code=201)
async def publish_eval_report(
    body: PublishEvalReportBody,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_APPROVE_REPORTS)),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """Publishes this quarter's eval report from the engagement's latest
    champion-mode standing runs. No measured runs, no publication — the
    call refuses rather than publishing an empty report. Publishing a
    period again supersedes the previous report for that period."""
    created = await service.publish_eval_report(
        engagement_id=membership.engagement_id,
        period=body.period,
        actor_id=membership.user_id,
    )
    return _eval_report_response(created)


@router.get("/v1/engagements/{engagement_id}/trust/eval-reports/{report_id}")
async def get_eval_report(
    report_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """One published eval report — the snapshot as published, with its
    method, golden-set description and known limits."""
    report = await service.get_eval_report(
        engagement_id=membership.engagement_id, report_id=report_id
    )
    return _eval_report_response(report)


@router.get("/v1/engagements/{engagement_id}/trust/disclosure")
async def get_engagement_disclosure(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: TrustService = Depends(get_trust_service),
) -> dict[str, object]:
    """The per-engagement disclosure: the automated-decision text and the
    reliance note, scoped to this engagement for its file."""
    return service.get_engagement_disclosure(engagement_id=membership.engagement_id)
