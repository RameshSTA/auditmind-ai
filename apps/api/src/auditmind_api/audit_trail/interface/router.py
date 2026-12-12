"""HTTP routes for the audit_trail bounded context — read access to the append-only event
history other contexts' disposition actions write, plus one narrow write endpoint: the agent
orchestrator reporting its own runs' terminal outcomes (``agent.run_completed``). That endpoint
accepts exactly one fixed action and is the only POST in this context; no UPDATE or DELETE grant
exists on this table for any application role."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from auditmind_api.audit_trail.application.services import AuditTrailService
from auditmind_api.audit_trail.domain.entities import ActorType, AuditEvent
from auditmind_api.audit_trail.interface.dependencies import get_audit_trail_service
from auditmind_api.audit_trail.interface.schemas import (
    AGENT_RUN_TERMINAL_STATUSES,
    AgentRunCompletedRequest,
    SetRetentionRequest,
)
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import (
    CAN_APPROVE_REPORTS,
    CAN_AUTHOR_FINDINGS,
    CAN_READ_FINDINGS,
)

router = APIRouter(tags=["audit_trail"])


def _audit_event_response(event: AuditEvent) -> dict[str, object]:
    return {
        "id": event.id,
        "engagement_id": event.engagement_id,
        "actor_type": event.actor_type.value,
        "actor_id": event.actor_id,
        "action": event.action,
        "subject_type": event.subject_type,
        "subject_id": event.subject_id,
        "before_state": event.before_state,
        "after_state": event.after_state,
        "occurred_at": event.occurred_at.isoformat(),
        "prev_hash": event.prev_hash,
        "entry_hash": event.entry_hash,
    }


@router.get("/v1/engagements/{engagement_id}/audit-events")
async def list_audit_events(
    action: str | None = None,
    actor_id: str | None = None,
    subject_type: str | None = None,
    limit: int = 200,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    audit_trail_service: AuditTrailService = Depends(get_audit_trail_service),
) -> list[dict[str, object]]:
    """Reads the append-only audit history — every event here was written by another context's own
    disposition action (finding confirm/reject, anomaly disposition) or by the agent orchestrator
    reporting a run's terminal outcome (``POST .../audit-events/agent-run``), never by a caller of
    this route directly; no UPDATE or DELETE grant exists on this table for any application role,
    and this route doesn't even offer a POST to begin with. Newest first; ``limit`` is 1–1000
    (default 200)."""
    if limit < 1 or limit > 1000:
        raise ValidationError("limit must be between 1 and 1000.")
    events = await audit_trail_service.list_events(
        membership.engagement_id,
        action=action or None,
        actor_id=actor_id or None,
        subject_type=subject_type or None,
        limit=limit,
    )
    return [_audit_event_response(e) for e in events]


@router.post("/v1/engagements/{engagement_id}/audit-events/agent-run", status_code=201)
async def record_agent_run_completed(
    body: AgentRunCompletedRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    audit_trail_service: AuditTrailService = Depends(get_audit_trail_service),
) -> dict[str, object]:
    """Records one agent run's terminal outcome in the engagement's audit trail
    (``agent.run_completed`` — or ``agent.run_killed`` for a force-killed
    run) — the bridge that closes the Wave 3 gap where the agent
    orchestrator's runs lived only in its own service (LangGraph checkpoints, eval runs)
    and never appeared in the audit trail a reviewer actually reads.

    Deliberately narrow: this is the context's only write endpoint, and it accepts exactly
    one fixed action, one fixed actor type (``agent``) and one fixed subject type
    (``agent_run``) — a caller cannot record an arbitrary audit event through it, and a
    non-terminal status (``running``, ``awaiting_human_review``) is a 422, not a
    recorded event. The caller must hold a run-starting role (Auditor, Fraud Analyst,
    Compliance Manager — the same roles that may start a run), and the recording member's
    id is stored in ``after_state.initiated_by`` so a fabricated entry is attributable
    to a real member instead of anonymous. The entry is hash-chained exactly like every
    other event the repository writes.

    Honest limit: the run is NOT verified against the orchestrator's own run row here —
    no API→orchestrator client exists — so the recorded outcome is the caller's claim,
    attributable to them, not an independently verified fact. The only caller in the
    system is the orchestrator bridge, which forwards the run initiator's own bearer
    token after a run reaches a terminal status. Verifying the run id / use case /
    status against the orchestrator before recording is the remaining hardening step.
    """
    if body.status not in AGENT_RUN_TERMINAL_STATUSES:
        raise ValidationError(
            "status must be a terminal agent-run outcome: "
            + ", ".join(sorted(AGENT_RUN_TERMINAL_STATUSES))
            + "."
        )
    # A killed run is its own action in the trail — a force-kill is a
    # governance act, not a completion — while every other terminal outcome
    # stays ``agent.run_completed`` as before.
    action = "agent.run_killed" if body.status == "killed" else "agent.run_completed"
    event = await audit_trail_service.record_event(
        engagement_id=membership.engagement_id,
        actor_type=ActorType.AGENT,
        actor_id=body.run_id,
        action=action,
        subject_type="agent_run",
        subject_id=body.run_id,
        before_state=None,
        after_state={
            "run_id": body.run_id,
            "use_case": body.use_case,
            "status": body.status,
            "initiated_by": membership.user_id,
        },
    )
    return _audit_event_response(event)


@router.get("/v1/engagements/{engagement_id}/audit-trail/verify")
async def verify_audit_trail(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    audit_trail_service: AuditTrailService = Depends(get_audit_trail_service),
) -> dict[str, object]:
    """Re-computes the engagement's hash chain, oldest first, and reports
    intact or broken. ``checked`` counts hashed entries actually verified;
    ``legacy_unhashed`` counts rows written before chaining existed (reported
    separately, never as broken); a broken chain names the first failing
    entry and why."""
    verification = await audit_trail_service.verify_chain(membership.engagement_id)
    return {
        "engagement_id": membership.engagement_id,
        "intact": verification.intact,
        "checked": verification.checked,
        "legacy_unhashed": verification.legacy_unhashed,
        "retention_truncated": verification.retention_truncated,
        "first_broken_event_id": verification.first_broken_event_id,
        "first_broken_reason": verification.first_broken_reason,
    }


@router.get("/v1/engagements/{engagement_id}/audit-trail/retention")
async def get_retention(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    audit_trail_service: AuditTrailService = Depends(get_audit_trail_service),
) -> dict[str, object]:
    """The engagement's audit-trail retention setting — the persisted value
    when one exists, else the 7-year default (``is_default: true``)."""
    setting = await audit_trail_service.get_retention(membership.engagement_id)
    return {
        "engagement_id": setting.engagement_id,
        "retain_years": setting.retain_years,
        "is_default": setting.is_default,
        "updated_by": setting.updated_by,
        "updated_at": setting.updated_at.isoformat() if setting.updated_at else None,
    }


@router.put("/v1/engagements/{engagement_id}/audit-trail/retention")
async def set_retention(
    body: SetRetentionRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_APPROVE_REPORTS)),
    db_user: User = Depends(get_current_db_user),
    audit_trail_service: AuditTrailService = Depends(get_audit_trail_service),
) -> dict[str, object]:
    """Sets the engagement's audit-trail retention period (1–10 years).
    Compliance Manager / CAE only — retention is a governance decision, not
    an auditor's preference. The setting is persisted and records who
    changed it; it does not itself delete anything — deletion is
    ``scripts/retention_enforce.py``'s job, which reads this setting."""
    setting = await audit_trail_service.set_retention(
        engagement_id=membership.engagement_id,
        retain_years=body.retain_years,
        updated_by=db_user.id,
    )
    return {
        "engagement_id": setting.engagement_id,
        "retain_years": setting.retain_years,
        "is_default": setting.is_default,
        "updated_by": setting.updated_by,
        "updated_at": setting.updated_at.isoformat() if setting.updated_at else None,
    }
