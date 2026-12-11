"""Application service for the Trust Pack (Wave 4).

Everything the Trust Centre shows is either a stored row (checklist,
sub-processors, report requests, published eval reports) or a value
generated from real registry + eval data (model cards, eval-report rows).
Nothing here invents a number: a model card with no measured eval run
says ``eval: null``; an eval report with no measured champion-mode runs
refuses to publish at all.

Wave E adds the SOC 2 Type II readiness tracker: the eight real steps
from auditor selection to the Type II report, each with honest statuses,
real dates, an owner, an evidence link and — for the two reports — the
auditor's report reference. The tracker refuses to mark Type II complete
without that reference, and completing the final step is the one path
that flips the SOC 2 Type II control to implemented. The same record is
what unblocks fulfilling a SOC 2 report request: fulfilment still means
a report was actually sent, and now the service checks that one exists
instead of refusing outright.

Audit anchoring: the append-only trail is engagement-scoped
(``audit_trail.events.engagement_id`` is NOT NULL), but the checklist,
sub-processors and report requests are firm-level. A global admin act is
therefore anchored to the acting admin's engagement — the first engagement
where they hold the Admin role — and the event's ``after_state`` names the
trust subject, so the anchor is visible, not hidden. Engagement-scoped acts
(eval-report publication) anchor to their own engagement.
"""

from __future__ import annotations

import calendar
import re
from datetime import UTC, datetime
from typing import Any

from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.trust.domain import disclosures
from auditmind_api.trust.domain.entities import (
    READINESS_STEP_ORDER,
    ConstitutionPublication,
    EvalReport,
    EvalReportModelRow,
    EvalReportStatus,
    ModelCard,
    ReadinessStepStatus,
    RegistryVersionRow,
    ReportRequest,
    ReportRequestStatus,
    Soc2Control,
    Soc2ControlStatus,
    StandingRunRow,
    TypeIiReadinessStep,
)
from auditmind_api.trust.domain.ports import (
    AuditTrailRecorder,
    ConstitutionLookup,
    RegistryEvalLookup,
    TrustRepository,
)

_PERIOD_RE = re.compile(r"^\d{4}-Q[1-4]$")

#: Report-request status transitions — a request moves forward through NDA
#: to fulfilment, or is declined. There is no path back from fulfilled, and
#: no way to mark a report fulfilled without it first being under NDA:
#: fulfilling a request means a report was actually sent.
_ALLOWED_REQUEST_TRANSITIONS: dict[ReportRequestStatus, frozenset[ReportRequestStatus]] = {
    ReportRequestStatus.REQUESTED: frozenset(
        {ReportRequestStatus.UNDER_NDA, ReportRequestStatus.DECLINED}
    ),
    ReportRequestStatus.UNDER_NDA: frozenset(
        {ReportRequestStatus.FULFILLED, ReportRequestStatus.DECLINED}
    ),
    ReportRequestStatus.FULFILLED: frozenset(),
    ReportRequestStatus.DECLINED: frozenset(),
}

#: Readiness-step status transitions. A step moves forward through work,
#: sideways into ``blocked`` when it cannot proceed, and back out of
#: ``complete`` only by reopening it — there is no path from ``complete``
#: to ``not_started`` (completed work stays on the record; reopen it and
#: finish it again instead).
_ALLOWED_STEP_TRANSITIONS: dict[ReadinessStepStatus, frozenset[ReadinessStepStatus]] = {
    ReadinessStepStatus.NOT_STARTED: frozenset(
        {
            ReadinessStepStatus.IN_PROGRESS,
            ReadinessStepStatus.BLOCKED,
            ReadinessStepStatus.COMPLETE,
        }
    ),
    ReadinessStepStatus.IN_PROGRESS: frozenset(
        {
            ReadinessStepStatus.BLOCKED,
            ReadinessStepStatus.COMPLETE,
            ReadinessStepStatus.NOT_STARTED,
        }
    ),
    ReadinessStepStatus.BLOCKED: frozenset(
        {ReadinessStepStatus.IN_PROGRESS, ReadinessStepStatus.NOT_STARTED}
    ),
    ReadinessStepStatus.COMPLETE: frozenset({ReadinessStepStatus.IN_PROGRESS}),
}


def add_months(moment: datetime, months: int) -> datetime:
    """``moment`` plus ``months`` calendar months, clamping the day (31
    January + 1 month is 28/29 February, not 3 March). The observation
    window is 3–12 calendar months, not 90–360 days."""
    month_index = moment.month - 1 + months
    year = moment.year + month_index // 12
    month = month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def readiness_overall_status(steps: list[TypeIiReadinessStep]) -> str:
    """The tracker's headline status: complete only when every step is,
    not started only when none has begun, blocked when any step is
    blocked, in progress otherwise."""
    if not steps:
        return ReadinessStepStatus.NOT_STARTED.value
    statuses = {step.status for step in steps}
    if statuses == {ReadinessStepStatus.COMPLETE}:
        return ReadinessStepStatus.COMPLETE.value
    if statuses == {ReadinessStepStatus.NOT_STARTED}:
        return ReadinessStepStatus.NOT_STARTED.value
    if ReadinessStepStatus.BLOCKED in statuses:
        return ReadinessStepStatus.BLOCKED.value
    return ReadinessStepStatus.IN_PROGRESS.value


def _check_step_complete(
    step: TypeIiReadinessStep,
    *,
    merged: TypeIiReadinessStep,
    steps: list[TypeIiReadinessStep],
    controls: list[Soc2Control],
) -> None:
    """The evidence a step needs before it may be marked complete.
    Raises ``ValidationError`` with the missing piece named — a refusal
    is the honest answer when the evidence is not there yet."""
    order = {code: index for index, code in enumerate(READINESS_STEP_ORDER)}
    position = order.get(step.step_code, 0)
    earlier = [s for s in steps if order.get(s.step_code, 0) < position]
    incomplete = [s.step_code for s in earlier if s.status is not ReadinessStepStatus.COMPLETE]
    if incomplete:
        raise ValidationError(
            f"Complete {', '.join(incomplete)} before completing "
            f"{step.step_code}: the steps happen in order."
        )
    if step.step_code == "auditor-selection":
        if not (merged.owner or "").strip():
            raise ValidationError(
                "Completing auditor selection requires an owner — the "
                "person running the selection."
            )
        if not (merged.evidence_link or "").strip():
            raise ValidationError(
                "Completing auditor selection requires an evidence link — "
                "the engagement letter with the audit firm."
            )
    elif step.step_code == "observation-window-start":
        if merged.started_at is None:
            raise ValidationError(
                "Starting the observation window requires a start date — "
                "the window cannot be backdated or left dateless."
            )
        if merged.observation_months is None or not 3 <= merged.observation_months <= 12:
            raise ValidationError(
                "Starting the observation window requires a length of 3–12 "
                "months: a Type II report needs 3–12 months of operating "
                "effectiveness and cannot be compressed."
            )
    elif step.step_code == "evidence-collection":
        if not (merged.evidence_link or "").strip():
            raise ValidationError(
                "Completing evidence collection requires an evidence link — "
                "the evidence index for the controls."
            )
        not_started = [
            c.control_code
            for c in controls
            if c.control_code != "SOC2-TYPE-II" and c.status is Soc2ControlStatus.NOT_STARTED
        ]
        if not_started:
            raise ValidationError(
                "Evidence collection cannot be complete while controls are "
                f"still not started: {', '.join(sorted(not_started))}."
            )
    elif step.step_code == "control-testing":
        if not (merged.evidence_link or "").strip():
            raise ValidationError(
                "Completing control testing requires an evidence link — "
                "the auditor's test results."
            )
    elif step.step_code == "exceptions-remediation":
        if not (merged.evidence_link or "").strip():
            raise ValidationError(
                "Completing exceptions / remediation requires an evidence "
                "link — the exception log, including when it records zero "
                "exceptions."
            )
    elif step.step_code == "type-i-report":
        if not (merged.report_reference or "").strip():
            raise ValidationError(
                "Completing the Type I report requires the auditor's report "
                "reference — a report is a document with a reference, not "
                "a status flip."
            )
    elif step.step_code == "type-ii-observation":
        clock = next((c for c in controls if c.control_code == "SOC2-TYPE-II"), None)
        if clock is None or clock.observation_started_at is None:
            raise ValidationError(
                "The Type II observation period cannot complete before the "
                "observation window has started."
            )
        if merged.completed_at is None:
            raise ValidationError(
                "Completing the observation period requires a completion "
                "date — the date the window actually ended."
            )
        ends_at = clock.observation_ends_at
        if ends_at is not None and merged.completed_at < ends_at:
            raise ValidationError(
                "The Type II observation period cannot complete before the "
                f"window ends ({ends_at.date().isoformat()}): the calendar "
                "is the evidence, not a status flip."
            )
    elif step.step_code == "type-ii-report":
        if not (merged.report_reference or "").strip():
            raise ValidationError(
                "SOC 2 Type II cannot be marked complete without the "
                "auditor's Type II report reference. Record the report — "
                "firm, report id, period covered — or leave the step "
                "incomplete. There is no certified flag without a report."
            )


def quarter_period(when: datetime | None = None) -> str:
    """The ``YYYY-QN`` period containing ``when`` (now, UTC, by default)."""
    moment = when or datetime.now(UTC)
    return f"{moment.year}-Q{(moment.month - 1) // 3 + 1}"


def _metric(aggregate: dict[str, Any], name: str) -> float | None:
    value = aggregate.get(name)
    return float(value) if isinstance(value, int | float) else None


def rule_false_positive_rate(rule_metrics: dict[str, Any] | None) -> float | None:
    """The rule engine's false-positive rate on the labelled sample
    population: total false positives over total flagged, across measurable
    rules. ``None`` when the run had no labels (``labels_available`` false),
    no measurable rules, or nothing was flagged — an unmeasured rate, never
    a zero that would read as a measured perfect score."""
    if not isinstance(rule_metrics, dict):
        return None
    if not rule_metrics.get("labels_available"):
        return None
    rules = rule_metrics.get("rules")
    if not isinstance(rules, list):
        return None
    false_positives = 0
    flagged = 0
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("measurable", True):
            continue
        fp = rule.get("false_positives")
        tp = rule.get("true_positives")
        if not isinstance(fp, int) or not isinstance(tp, int):
            continue
        false_positives += fp
        flagged += tp + fp
    if flagged == 0:
        return None
    return false_positives / flagged


def build_model_row(run: StandingRunRow) -> EvalReportModelRow:
    """One published per-model row from a standing run — the run's aggregate
    is the single source; the row cites the run id so a reader can check it."""
    aggregate = run.aggregate
    return EvalReportModelRow(
        model_alias=run.model_alias or "unknown",
        run_id=run.id,
        run_at=run.created_at,
        case_count=run.case_count,
        pass_count=run.pass_count,
        citation_precision=_metric(aggregate, "citation_precision"),
        citation_recall=_metric(aggregate, "citation_recall"),
        abstention_rate=_metric(aggregate, "abstention_rate"),
        canary_cases=(
            int(aggregate["canary_cases"])
            if isinstance(aggregate.get("canary_cases"), int)
            else None
        ),
        false_positive_rate=rule_false_positive_rate(
            aggregate.get("rule_metrics")
            if isinstance(aggregate.get("rule_metrics"), dict)
            else None
        ),
        cost_per_task_usd=_metric(aggregate, "cost_per_task_usd"),
        latency_p50_ms=_metric(aggregate, "latency_p50_ms"),
        latency_p95_ms=_metric(aggregate, "latency_p95_ms"),
    )


def build_model_card(
    version: RegistryVersionRow, *, latest_run: StandingRunRow | None
) -> ModelCard:
    """A model card from one registry version plus its latest measured run.

    The eval numbers prefer the version's recorded ``eval_scores`` (the
    numbers the promotion gate judged, with the run that measured them);
    when the version has none recorded, the latest champion-mode standing
    run's aggregate supplies them; when neither exists the card reports no
    eval numbers at all. Intended use and limits come from the alias's
    configured role, never from a vendor benchmark.
    """
    eval_scores: dict[str, Any] | None = None
    eval_run_id: str | None = None
    if version.eval_scores:
        eval_scores = dict(version.eval_scores)
        eval_run_id = version.eval_run_id
    elif latest_run is not None:
        aggregate = latest_run.aggregate
        eval_scores = {
            name: aggregate[name]
            for name in (
                "citation_precision",
                "citation_recall",
                "abstention_rate",
                "canary_cases",
                "cost_per_task_usd",
                "latency_p50_ms",
                "latency_p95_ms",
            )
            if isinstance(aggregate.get(name), int | float)
        } or None
        eval_run_id = latest_run.id
    provider_key = version.provider.lower()
    return ModelCard(
        alias=version.alias,
        vendor_model_id=version.vendor_model_id,
        provider=version.provider,
        role=version.alias_role,
        status=version.status,
        residency=version.residency,
        residency_note=disclosures.RESIDENCY_NOTES.get(
            version.residency, "Residency label not recognised."
        ),
        intended_use=disclosures.MODEL_INTENDED_USE.get(
            version.alias, "No intended use is configured for this alias."
        ),
        known_limits=(
            disclosures.MODEL_KNOWN_LIMITS_GENERIC
            + (
                f" {disclosures.MODEL_KNOWN_LIMITS[version.alias]}"
                if version.alias in disclosures.MODEL_KNOWN_LIMITS
                else ""
            )
        ),
        data_handling=disclosures.PROVIDER_DATA_HANDLING.get(
            provider_key,
            "PII is redacted before sending. Confirm training, retention "
            "and residency in the signed DPA for this provider.",
        ),
        eval_scores=eval_scores,
        eval_run_id=eval_run_id,
        index_pricing=version.index_pricing,
        pricing_source=version.pricing_source,
        pricing_basis="INDEX",
        approver=version.approver,
        deployed_at=version.deployed_at,
    )


class TrustService:
    """Checklist, model cards, eval reports, sub-processors, disclosures."""

    def __init__(
        self,
        *,
        repository: TrustRepository,
        registry_lookup: RegistryEvalLookup,
        audit_recorder: AuditTrailRecorder,
        constitution_lookup: ConstitutionLookup | None = None,
    ) -> None:
        self._repository = repository
        self._lookup = registry_lookup
        self._audit = audit_recorder
        self._constitution = constitution_lookup

    # -- SOC 2 checklist -------------------------------------------------

    async def get_checklist(self) -> dict[str, Any]:
        """The checklist plus the Type II clock, derived from the seeded
        Type II row — one source of truth, not a second hardcoded clock."""
        controls = await self._repository.list_soc2_controls()
        clock = next((c for c in controls if c.control_code == "SOC2-TYPE-II"), None)
        return {
            "controls": controls,
            "type_ii": {
                "status": clock.status.value if clock else "not_started",
                "observation_started_at": (
                    clock.observation_started_at.isoformat()
                    if clock and clock.observation_started_at
                    else None
                ),
                "observation_ends_at": (
                    clock.observation_ends_at.isoformat()
                    if clock and clock.observation_ends_at
                    else None
                ),
                "observation_window_months": "3–12",
                "note": "A Type II report needs 3–12 months of operating "
                "effectiveness and cannot be compressed. No Type II report "
                "exists yet, and none is claimed.",
            },
        }

    async def update_control(
        self,
        control_id: str,
        *,
        status: str,
        actor_id: str,
        anchor_engagement_id: str,
    ) -> Soc2Control:
        """Admin-only status change (the router enforces admin). The audit
        event anchors to the acting admin's engagement (see module docstring)."""
        try:
            new_status = Soc2ControlStatus(status)
        except ValueError:
            raise ValidationError(
                "status must be one of "
                + ", ".join(s.value for s in Soc2ControlStatus)
                + f"; got {status!r}."
            ) from None
        control = await self._repository.get_soc2_control(control_id)
        if control is None:
            raise NotFoundError(f"No SOC 2 control {control_id}.")
        if control.control_code == "SOC2-TYPE-II" and new_status in (
            Soc2ControlStatus.IMPLEMENTED,
            Soc2ControlStatus.IN_PROGRESS,
        ):
            # The clock row moves only when an observation window really
            # starts (with dates); a bare status flip would claim progress
            # the calendar does not support.
            raise ValidationError(
                "The Type II observation row cannot be marked in progress "
                "or implemented by a status edit alone: starting the window "
                "means recording observation_started_at, which this endpoint "
                "does not do."
            )
        updated = await self._repository.update_soc2_control(
            control_id, status=new_status, updated_by=actor_id
        )
        if updated is None:  # pragma: no cover - repository already found it
            raise NotFoundError(f"No SOC 2 control {control_id}.")
        await self._audit.record(
            engagement_id=anchor_engagement_id,
            actor_id=actor_id,
            action="trust.soc2_control_updated",
            subject_type="soc2_control",
            subject_id=control_id,
            before_state={"status": control.status.value},
            after_state={"status": updated.status.value},
        )
        return updated

    # -- SOC 2 Type II readiness tracker (Wave E) -------------------------

    async def get_readiness_tracker(self) -> dict[str, Any]:
        """The eight steps, the headline status, the live per-control
        evidence coverage (read from the checklist, not duplicated), and
        the Type II position: ``certified`` is true only when the final
        step is complete with a real auditor report reference."""
        steps = await self._repository.list_readiness_steps()
        controls = await self._repository.list_soc2_controls()
        non_clock = [c for c in controls if c.control_code != "SOC2-TYPE-II"]
        report_step = next((s for s in steps if s.step_code == "type-ii-report"), None)
        certified = bool(
            report_step is not None
            and report_step.status is ReadinessStepStatus.COMPLETE
            and (report_step.report_reference or "").strip()
        )
        return {
            "steps": steps,
            "overall_status": readiness_overall_status(steps),
            "evidence_coverage": {
                "total": len(non_clock),
                "implemented": sum(
                    1 for c in non_clock if c.status is Soc2ControlStatus.IMPLEMENTED
                ),
                "in_progress": sum(
                    1 for c in non_clock if c.status is Soc2ControlStatus.IN_PROGRESS
                ),
                "not_started": sum(
                    1 for c in non_clock if c.status is Soc2ControlStatus.NOT_STARTED
                ),
            },
            "type_ii": {
                "status": (report_step.status.value if report_step else "not_started"),
                "report_reference": (report_step.report_reference if report_step else None),
                "certified": certified,
                "note": (
                    "SOC 2 Type II is certified only when the auditor's "
                    "Type II report exists and its reference is recorded "
                    "here. No report, no claim — the tracker records the "
                    "work, it does not grant the badge."
                    if not certified
                    else "The auditor's Type II report is recorded: see "
                    "the report reference on the final step."
                ),
            },
        }

    async def update_readiness_step(
        self,
        step_code: str,
        *,
        status: str | None = None,
        owner: str | None = None,
        evidence_link: str | None = None,
        notes: str | None = None,
        report_reference: str | None = None,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        observation_months: int | None = None,
        actor_id: str,
        anchor_engagement_id: str,
    ) -> TypeIiReadinessStep:
        """Admin / Compliance Manager status change (the router enforces
        the role). Field updates and the status change arrive together;
        moving to ``in_progress`` stamps ``started_at`` and moving to
        ``complete`` stamps ``completed_at`` when the caller does not give
        real dates — the dates are the record, so they are never left
        blank by a status flip. Completing a step enforces the order and
        the step's evidence rules (see ``_check_step_complete``); the
        window start also sets the Type II control clock, and the final
        step completing with a report reference is the one path that
        flips the Type II control to implemented."""
        step = await self._repository.get_readiness_step(step_code)
        if step is None:
            raise NotFoundError(f"No readiness step {step_code}.")
        if (
            status is None
            and owner is None
            and evidence_link is None
            and notes is None
            and report_reference is None
            and started_at is None
            and completed_at is None
            and observation_months is None
        ):
            raise ValidationError("Nothing to update: give a status or a field.")
        new_status = step.status
        if status is not None:
            try:
                new_status = ReadinessStepStatus(status)
            except ValueError:
                raise ValidationError(
                    "status must be one of "
                    + ", ".join(s.value for s in ReadinessStepStatus)
                    + f"; got {status!r}."
                ) from None
            if new_status not in _ALLOWED_STEP_TRANSITIONS[step.status]:
                raise ValidationError(
                    f"A readiness step cannot move from "
                    f"{step.status.value} to {new_status.value}."
                )
        if observation_months is not None:
            if step.step_code != "observation-window-start":
                raise ValidationError(
                    "observation_months only applies to the " "observation-window-start step."
                )
            if not 3 <= observation_months <= 12:
                raise ValidationError(
                    "observation_months must be 3–12: a Type II report "
                    "needs 3–12 months of operating effectiveness."
                )
        merged = TypeIiReadinessStep(
            **{
                **step.__dict__,
                "status": new_status,
                "owner": step.owner if owner is None else (owner.strip() or None),
                "evidence_link": (
                    step.evidence_link if evidence_link is None else evidence_link.strip()
                ),
                "notes": step.notes if notes is None else notes.strip(),
                "report_reference": (
                    step.report_reference
                    if report_reference is None
                    else (report_reference.strip() or None)
                ),
                "started_at": step.started_at if started_at is None else started_at,
                "completed_at": (step.completed_at if completed_at is None else completed_at),
                "observation_months": (
                    step.observation_months if observation_months is None else observation_months
                ),
            }
        )
        now = datetime.now(UTC)
        if (
            new_status is ReadinessStepStatus.IN_PROGRESS
            and step.status is not ReadinessStepStatus.IN_PROGRESS
            and merged.started_at is None
        ):
            merged = TypeIiReadinessStep(**{**merged.__dict__, "started_at": now})
        if new_status is ReadinessStepStatus.COMPLETE and merged.completed_at is None:
            merged = TypeIiReadinessStep(**{**merged.__dict__, "completed_at": now})
        if (
            new_status is ReadinessStepStatus.COMPLETE
            and merged.started_at is None
            and step.step_code != "observation-window-start"
        ):
            # Completed in one move (not_started straight to complete):
            # the work started no later than it finished. The window-start
            # step is exempt: its start date is the evidence and must be
            # supplied by the caller, never defaulted.
            merged = TypeIiReadinessStep(**{**merged.__dict__, "started_at": merged.completed_at})
        if new_status is not ReadinessStepStatus.COMPLETE:
            merged = TypeIiReadinessStep(**{**merged.__dict__, "completed_at": None})
        if (
            merged.started_at is not None
            and merged.completed_at is not None
            and merged.completed_at < merged.started_at
        ):
            raise ValidationError("completed_at cannot be before started_at.")
        steps = await self._repository.list_readiness_steps()
        controls = await self._repository.list_soc2_controls()
        if new_status is ReadinessStepStatus.COMPLETE:
            _check_step_complete(step, merged=merged, steps=steps, controls=controls)
        if (
            step.status is ReadinessStepStatus.COMPLETE
            and new_status is not ReadinessStepStatus.COMPLETE
        ):
            order = {code: i for i, code in enumerate(READINESS_STEP_ORDER)}
            position = order.get(step.step_code, 0)
            later_complete = [
                s.step_code
                for s in steps
                if order.get(s.step_code, 0) > position and s.status is ReadinessStepStatus.COMPLETE
            ]
            if later_complete:
                raise ValidationError(
                    f"Reopen {', '.join(later_complete)} before reopening "
                    f"{step.step_code}: later steps already record it done."
                )
        updated = await self._repository.update_readiness_step(
            step_code,
            status=merged.status,
            owner=merged.owner,
            started_at=merged.started_at,
            completed_at=merged.completed_at,
            evidence_link=merged.evidence_link,
            notes=merged.notes,
            report_reference=merged.report_reference,
            observation_months=merged.observation_months,
            updated_by=actor_id,
        )
        if updated is None:  # pragma: no cover - repository already found it
            raise NotFoundError(f"No readiness step {step_code}.")
        after_state: dict[str, object] = {
            "status": updated.status.value,
            "report_reference": updated.report_reference,
            "owner": updated.owner,
        }
        if (
            step.step_code == "observation-window-start"
            and new_status is ReadinessStepStatus.COMPLETE
        ):
            assert updated.started_at is not None
            assert updated.observation_months is not None
            ends_at = add_months(updated.started_at, updated.observation_months)
            clock = await self._repository.set_soc2_control_observation_window(
                "SOC2-TYPE-II",
                status=Soc2ControlStatus.IN_PROGRESS,
                started_at=updated.started_at,
                ends_at=ends_at,
                updated_by=actor_id,
            )
            if clock is None:
                raise ValidationError(
                    "The SOC 2 Type II control row is missing: the "
                    "observation window cannot start without it."
                )
            after_state["observation_started_at"] = updated.started_at.isoformat()
            after_state["observation_ends_at"] = ends_at.isoformat()
        if step.step_code == "type-ii-report" and new_status is ReadinessStepStatus.COMPLETE:
            clock = next((c for c in controls if c.control_code == "SOC2-TYPE-II"), None)
            if clock is None:
                raise ValidationError(
                    "The SOC 2 Type II control row is missing: the report "
                    "cannot be recorded without it."
                )
            await self._repository.update_soc2_control(
                clock.id, status=Soc2ControlStatus.IMPLEMENTED, updated_by=actor_id
            )
            after_state["soc2_type_ii"] = "implemented"
        if (
            step.step_code == "type-ii-report"
            and step.status is ReadinessStepStatus.COMPLETE
            and new_status is not ReadinessStepStatus.COMPLETE
        ):
            clock = next((c for c in controls if c.control_code == "SOC2-TYPE-II"), None)
            if clock is not None and clock.status is Soc2ControlStatus.IMPLEMENTED:
                await self._repository.update_soc2_control(
                    clock.id,
                    status=Soc2ControlStatus.IN_PROGRESS,
                    updated_by=actor_id,
                )
                after_state["soc2_type_ii"] = "in_progress"
        await self._audit.record(
            engagement_id=anchor_engagement_id,
            actor_id=actor_id,
            action="trust.readiness_step_updated",
            subject_type="readiness_step",
            subject_id=step.id,
            before_state={
                "status": step.status.value,
                "report_reference": step.report_reference,
            },
            after_state=after_state,
        )
        return updated

    # -- Sub-processors ---------------------------------------------------

    async def list_sub_processors(self) -> dict[str, Any]:
        return {
            "sub_processors": await self._repository.list_sub_processors(),
            "basis_note": disclosures.SUB_PROCESSOR_BASIS_NOTE,
            "isolation": disclosures.ISOLATION_STATEMENT,
        }

    # -- Model cards ------------------------------------------------------

    async def get_model_cards(self) -> list[ModelCard]:
        """One card per registry alias — the prod champion where one exists,
        else the alias's latest version. An alias with no registry row gets
        no card: cards are generated from registry data, never hand-written."""
        versions = await self._lookup.list_registry_versions()
        by_alias: dict[str, list[RegistryVersionRow]] = {}
        for version in versions:
            by_alias.setdefault(version.alias, []).append(version)
        cards: list[ModelCard] = []
        for alias in sorted(by_alias):
            rows = by_alias[alias]
            champion = next(
                (row for row in rows if row.alias_role == "champion" and row.status == "prod"),
                None,
            )
            chosen = champion or rows[0]
            # Cards use the version's recorded eval scores (the numbers the
            # promotion gate judged). Per-engagement latest runs feed the
            # published eval reports instead — a global card must not mix
            # runs from engagements the reader may not belong to.
            cards.append(build_model_card(chosen, latest_run=None))
        return cards

    # -- Audit Constitution ------------------------------------------------

    async def get_constitution(self) -> ConstitutionPublication:
        """The active Audit Constitution as published to buyers.

        Read from the agent service's ``agent.constitution_versions``
        (the single source of truth) — never a copy kept here. A 404
        when no version has been promoted yet is honest: the Trust
        Centre must not publish a constitution the system is not
        actually enforcing.
        """
        if self._constitution is None:
            raise NotFoundError("No Audit Constitution has been published yet.")
        publication = await self._constitution.get_active_constitution()
        if publication is None:
            raise NotFoundError("No Audit Constitution has been published yet.")
        return publication

    # -- Disclosures ------------------------------------------------------

    def get_automated_decisions_disclosure(self) -> dict[str, object]:
        return disclosures.AUTOMATED_DECISIONS_DISCLOSURE

    def get_reliance_note(self) -> dict[str, object]:
        return disclosures.RELIANCE_NOTE

    def get_engagement_disclosure(self, *, engagement_id: str) -> dict[str, object]:
        """The per-engagement disclosure: the automated-decision text plus
        the reliance note, scoped to one engagement for its file."""
        return {
            "engagement_id": engagement_id,
            "automated_decisions": disclosures.AUTOMATED_DECISIONS_DISCLOSURE,
            "reliance_note": disclosures.RELIANCE_NOTE,
            "isolation": disclosures.ISOLATION_STATEMENT,
        }

    # -- SOC 2 report requests --------------------------------------------

    async def request_report(
        self,
        *,
        requester_name: str,
        requester_email: str,
        organisation: str,
        actor_id: str,
        anchor_engagement_id: str,
    ) -> ReportRequest:
        if not requester_name.strip():
            raise ValidationError("A report request requires a requester name.")
        if "@" not in requester_email or not requester_email.strip():
            raise ValidationError("A report request requires a valid requester email.")
        if not organisation.strip():
            raise ValidationError("A report request requires an organisation.")
        created = await self._repository.create_report_request(
            request=ReportRequest(
                id="",
                requester_name=requester_name.strip(),
                requester_email=requester_email.strip(),
                organisation=organisation.strip(),
                status=ReportRequestStatus.REQUESTED,
                requested_by=actor_id,
            )
        )
        await self._audit.record(
            engagement_id=anchor_engagement_id,
            actor_id=actor_id,
            action="trust.report_requested",
            subject_type="report_request",
            subject_id=created.id,
            before_state=None,
            after_state={
                "status": created.status.value,
                "organisation": created.organisation,
            },
        )
        return created

    async def list_report_requests(self) -> list[ReportRequest]:
        return await self._repository.list_report_requests()

    async def update_report_request(
        self,
        request_id: str,
        *,
        status: str,
        actor_id: str,
        anchor_engagement_id: str,
    ) -> ReportRequest:
        try:
            new_status = ReportRequestStatus(status)
        except ValueError:
            raise ValidationError(
                "status must be one of "
                + ", ".join(s.value for s in ReportRequestStatus)
                + f"; got {status!r}."
            ) from None
        current = await self._repository.get_report_request(request_id)
        if current is None:
            raise NotFoundError(f"No report request {request_id}.")
        if new_status not in _ALLOWED_REQUEST_TRANSITIONS[current.status]:
            raise ValidationError(
                f"A report request cannot move from {current.status.value} "
                f"to {new_status.value}."
            )
        if new_status is ReportRequestStatus.FULFILLED:
            # Fulfilling means a report was actually sent. The readiness
            # tracker is the record of whether one exists: fulfilment is
            # allowed only once the Type II report step is complete with
            # the auditor's report reference recorded.
            report_step = await self._repository.get_readiness_step("type-ii-report")
            if (
                report_step is None
                or report_step.status is not ReadinessStepStatus.COMPLETE
                or not (report_step.report_reference or "").strip()
            ):
                raise ValidationError(
                    "No SOC 2 Type II report exists to fulfil this request "
                    "with: the observation window has not completed and no "
                    "auditor report reference is recorded on the readiness "
                    "tracker. Keep the request at requested or under_nda "
                    "until a report exists."
                )
        updated = await self._repository.update_report_request_status(
            request_id, status=new_status.value
        )
        if updated is None:  # pragma: no cover - repository already found it
            raise NotFoundError(f"No report request {request_id}.")
        await self._audit.record(
            engagement_id=anchor_engagement_id,
            actor_id=actor_id,
            action="trust.report_request_status_updated",
            subject_type="report_request",
            subject_id=request_id,
            before_state={"status": current.status.value},
            after_state={"status": updated.status.value},
        )
        return updated

    # -- Published eval reports -------------------------------------------

    async def publish_eval_report(
        self,
        *,
        engagement_id: str,
        period: str | None,
        actor_id: str,
    ) -> EvalReport:
        """Publishes the quarter's eval report from the engagement's latest
        champion-mode standing runs — one row per measured model alias.
        With no measured runs there is nothing to publish, and the call
        refuses rather than publishing an empty report."""
        report_period = period or quarter_period()
        if not _PERIOD_RE.match(report_period):
            raise ValidationError(
                f"period must look like YYYY-QN (e.g. 2026-Q4); got {report_period!r}."
            )
        runs = await self._lookup.latest_champion_standing_runs(engagement_id=engagement_id)
        if not runs:
            raise ValidationError(
                "No measured champion-mode standing eval runs exist for this "
                "engagement — publish measured numbers or publish nothing. "
                "Run the standing eval first."
            )
        per_model = tuple(build_model_row(run) for run in runs)
        await self._repository.supersede_eval_reports(
            engagement_id=engagement_id, period=report_period
        )
        created = await self._repository.create_eval_report(
            report=EvalReport(
                id="",
                engagement_id=engagement_id,
                period=report_period,
                method=disclosures.EVAL_METHOD,
                golden_set=disclosures.GOLDEN_SET_DESCRIPTION,
                known_limits=disclosures.EVAL_KNOWN_LIMITS,
                per_model=per_model,
                published_by=actor_id,
                status=EvalReportStatus.PUBLISHED,
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="trust.eval_report_published",
            subject_type="eval_report",
            subject_id=created.id,
            before_state=None,
            after_state={
                "period": report_period,
                "models": [row.model_alias for row in per_model],
            },
        )
        return created

    async def list_eval_reports(self, *, engagement_id: str) -> list[EvalReport]:
        return await self._repository.list_eval_reports(engagement_id=engagement_id)

    async def get_eval_report(self, *, engagement_id: str, report_id: str) -> EvalReport:
        report = await self._repository.get_eval_report(
            engagement_id=engagement_id, report_id=report_id
        )
        if report is None:
            raise NotFoundError(f"No eval report {report_id}.")
        return report
