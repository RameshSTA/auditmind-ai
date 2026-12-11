"""Service tests for the Trust Pack — the service against fakes: the Type
II clock stays honest, the Type II row cannot be flipped by a status edit,
report fulfilment is refused while no report exists, an eval report
publishes only measured numbers (and refuses with no runs), publishing a
period again supersedes the old report, and model cards prefer the prod
champion and report unmeasured models as unmeasured."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.trust.application.services import (
    TrustService,
    add_months,
    readiness_overall_status,
)
from auditmind_api.trust.domain.entities import (
    READINESS_STEP_ORDER,
    ConstitutionPublication,
    EvalReport,
    EvalReportStatus,
    ReadinessStepStatus,
    RegistryVersionRow,
    ReportRequest,
    ReportRequestStatus,
    Soc2Control,
    Soc2ControlStatus,
    StandingRunRow,
    SubProcessor,
    TypeIiReadinessStep,
)

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"


def _control(code: str = "CC6-ACCESS-KEYS", status: str = "implemented") -> Soc2Control:
    return Soc2Control(
        id=f"ctl-{code}",
        criterion="CC6",
        control_code=code,
        title="Control",
        description="A control.",
        status=Soc2ControlStatus(status),
        evidence="A control.",
        evidence_link="apps/api/",
    )


def _type_ii_control() -> Soc2Control:
    return Soc2Control(
        id="ctl-type-ii",
        criterion="CC7",
        control_code="SOC2-TYPE-II",
        title="SOC 2 Type II observation window",
        description="No observation window has started.",
        status=Soc2ControlStatus.NOT_STARTED,
        evidence="No observation window has started.",
        evidence_link="docs/trust-pack-wave4.md",
    )


def _step(code: str) -> TypeIiReadinessStep:
    return TypeIiReadinessStep(
        id=f"step-{code}",
        step_code=code,
        title=f"Step {code}",
        description="A step on the road to Type II.",
        status=ReadinessStepStatus.NOT_STARTED,
    )


def _run(alias: str = "audit-primary") -> StandingRunRow:
    return StandingRunRow(
        id=f"run-{alias}",
        engagement_id=ENGAGEMENT_ID,
        model_alias=alias,
        eval_mode="champion",
        case_count=8,
        pass_count=7,
        aggregate={
            "eval_kind": "standing",
            "citation_precision": 0.9,
            "citation_recall": 0.85,
            "abstention_rate": 1.0,
            "canary_cases": 2,
            "cost_per_task_usd": 0.02,
            "latency_p50_ms": 1200.0,
            "latency_p95_ms": 2400.0,
            "rule_metrics": {"labels_available": False, "rules": []},
        },
        created_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    )


def _version(alias: str, *, role: str, status: str) -> RegistryVersionRow:
    return RegistryVersionRow(
        id=f"ver-{alias}-{role}",
        alias=alias,
        vendor_model_id=f"vendor/{alias}",
        provider="anthropic",
        status=status,
        alias_role=role,
        residency="global",
        eval_scores={"citation_precision": 0.9} if status == "prod" else None,
        eval_run_id="run-1" if status == "prod" else None,
    )


class FakeRepository:
    def __init__(self) -> None:
        self.controls = [_control(), _type_ii_control()]
        self.requests: list[ReportRequest] = []
        self.reports: list[EvalReport] = []
        self.steps = [_step(code) for code in READINESS_STEP_ORDER]

    async def list_soc2_controls(self) -> list[Soc2Control]:
        return list(self.controls)

    async def get_soc2_control(self, control_id: str) -> Soc2Control | None:
        return next((c for c in self.controls if c.id == control_id), None)

    async def update_soc2_control(
        self, control_id: str, *, status: Soc2ControlStatus, updated_by: str | None
    ) -> Soc2Control | None:
        for index, control in enumerate(self.controls):
            if control.id == control_id:
                updated = Soc2Control(
                    **{**control.__dict__, "status": status, "updated_by": updated_by}
                )
                self.controls[index] = updated
                return updated
        return None

    async def set_soc2_control_observation_window(
        self,
        control_code: str,
        *,
        status: Soc2ControlStatus,
        started_at: datetime,
        ends_at: datetime,
        updated_by: str | None,
    ) -> Soc2Control | None:
        for index, control in enumerate(self.controls):
            if control.control_code == control_code:
                updated = Soc2Control(
                    **{
                        **control.__dict__,
                        "status": status,
                        "observation_started_at": started_at,
                        "observation_ends_at": ends_at,
                        "updated_by": updated_by,
                    }
                )
                self.controls[index] = updated
                return updated
        return None

    async def list_readiness_steps(self) -> list[TypeIiReadinessStep]:
        return list(self.steps)

    async def get_readiness_step(self, step_code: str) -> TypeIiReadinessStep | None:
        return next((s for s in self.steps if s.step_code == step_code), None)

    async def update_readiness_step(
        self,
        step_code: str,
        *,
        status: ReadinessStepStatus,
        owner: str | None,
        started_at: datetime | None,
        completed_at: datetime | None,
        evidence_link: str,
        notes: str,
        report_reference: str | None,
        observation_months: int | None,
        updated_by: str | None,
    ) -> TypeIiReadinessStep | None:
        for index, step in enumerate(self.steps):
            if step.step_code == step_code:
                updated = TypeIiReadinessStep(
                    **{
                        **step.__dict__,
                        "status": status,
                        "owner": owner,
                        "started_at": started_at,
                        "completed_at": completed_at,
                        "evidence_link": evidence_link,
                        "notes": notes,
                        "report_reference": report_reference,
                        "observation_months": observation_months,
                        "updated_by": updated_by,
                    }
                )
                self.steps[index] = updated
                return updated
        return None

    async def list_sub_processors(self) -> list[SubProcessor]:
        return [
            SubProcessor(
                id="sub-1",
                provider="Anthropic",
                purpose="LLM inference",
                data_handled="Redacted text",
                trains_on_customer_data=False,
                retention="Zero-data-retention by default.",
                residency="Global",
            )
        ]

    async def create_report_request(self, *, request: ReportRequest) -> ReportRequest:
        created = ReportRequest(**{**request.__dict__, "id": "req-1"})
        self.requests.append(created)
        return created

    async def list_report_requests(self) -> list[ReportRequest]:
        return list(self.requests)

    async def get_report_request(self, request_id: str) -> ReportRequest | None:
        return next((r for r in self.requests if r.id == request_id), None)

    async def update_report_request_status(
        self, request_id: str, *, status: str
    ) -> ReportRequest | None:
        for index, request in enumerate(self.requests):
            if request.id == request_id:
                updated = ReportRequest(
                    **{**request.__dict__, "status": ReportRequestStatus(status)}
                )
                self.requests[index] = updated
                return updated
        return None

    async def create_eval_report(self, *, report: EvalReport) -> EvalReport:
        created = EvalReport(**{**report.__dict__, "id": "rep-1"})
        self.reports.append(created)
        return created

    async def list_eval_reports(self, *, engagement_id: str) -> list[EvalReport]:
        return [r for r in self.reports if r.engagement_id == engagement_id]

    async def get_eval_report(self, *, engagement_id: str, report_id: str) -> EvalReport | None:
        return next(
            (r for r in self.reports if r.id == report_id and r.engagement_id == engagement_id),
            None,
        )

    async def supersede_eval_reports(self, *, engagement_id: str, period: str) -> None:
        self.reports = [
            EvalReport(**{**r.__dict__, "status": EvalReportStatus.SUPERSEDED})
            if r.engagement_id == engagement_id
            and r.period == period
            and r.status is EvalReportStatus.PUBLISHED
            else r
            for r in self.reports
        ]


class FakeLookup:
    def __init__(self, runs: list[StandingRunRow] | None = None) -> None:
        self.runs = runs if runs is not None else [_run()]
        self.versions = [
            _version("audit-primary", role="challenger", status="dev"),
            _version("audit-primary", role="champion", status="prod"),
            _version("audit-cheap", role="challenger", status="dev"),
        ]

    async def list_registry_versions(self) -> list[RegistryVersionRow]:
        return list(self.versions)

    async def latest_champion_standing_runs(self, *, engagement_id: str) -> list[StandingRunRow]:
        return list(self.runs)

    async def latest_champion_standing_run(
        self, *, engagement_id: str, model_alias: str
    ) -> StandingRunRow | None:
        return next((r for r in self.runs if r.model_alias == model_alias), None)


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


def _service(
    repository: FakeRepository | None = None,
    lookup: FakeLookup | None = None,
    constitution: FakeConstitutionLookup | None = None,
) -> tuple[TrustService, FakeRepository, FakeAuditRecorder]:
    repository = repository or FakeRepository()
    audit = FakeAuditRecorder()
    return (
        TrustService(
            repository=repository,  # type: ignore[arg-type]
            registry_lookup=lookup or FakeLookup(),  # type: ignore[arg-type]
            audit_recorder=audit,  # type: ignore[arg-type]
            constitution_lookup=constitution,  # type: ignore[arg-type]
        ),
        repository,
        audit,
    )


_DEFAULT_PUBLICATION = ConstitutionPublication(
    id="const-1",
    version=1,
    title="Audit Constitution",
    content="# Audit Constitution — version 1\n\nGround every claim.",
    principles=(
        "Ground every claim",
        "Abstain when unsure",
        "Never post without approval",
        "Disclose uncertainty",
        "Never fabricate a citation",
        "Protect privacy",
        "The human auditor decides",
    ),
    enforced_by=(
        "System prompt",
        "Judge",
        "Deterministic hooks",
        "Human sign-off",
    ),
    published_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
)


class FakeConstitutionLookup:
    def __init__(self, publication: ConstitutionPublication | None = _DEFAULT_PUBLICATION) -> None:
        self.publication = publication

    async def get_active_constitution(self) -> ConstitutionPublication | None:
        return self.publication


async def test_constitution_returns_active_publication() -> None:
    service, _, _ = _service(constitution=FakeConstitutionLookup())
    publication = await service.get_constitution()
    assert publication.version == 1
    assert publication.title == "Audit Constitution"
    assert "Ground every claim" in publication.principles
    assert "Never fabricate a citation" in publication.principles
    assert len(publication.enforced_by) == 4


async def test_constitution_404s_when_nothing_promoted() -> None:
    service, _, _ = _service(constitution=FakeConstitutionLookup(publication=None))
    with pytest.raises(NotFoundError):
        await service.get_constitution()


async def test_constitution_404s_when_lookup_not_wired() -> None:
    service, _, _ = _service()
    with pytest.raises(NotFoundError):
        await service.get_constitution()


async def test_checklist_type_ii_clock_is_not_started() -> None:
    service, _, _ = _service()
    checklist = await service.get_checklist()
    type_ii = checklist["type_ii"]
    assert isinstance(type_ii, dict)
    assert type_ii["status"] == "not_started"
    assert type_ii["observation_started_at"] is None
    assert type_ii["observation_window_months"] == "3–12"
    assert "cannot be compressed" in str(type_ii["note"])


async def test_update_control_records_audit_event() -> None:
    service, _, audit = _service()
    updated = await service.update_control(
        "ctl-CC6-ACCESS-KEYS",
        status="in_progress",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is Soc2ControlStatus.IN_PROGRESS
    assert len(audit.events) == 1
    assert audit.events[0]["action"] == "trust.soc2_control_updated"
    assert audit.events[0]["engagement_id"] == ENGAGEMENT_ID
    assert audit.events[0]["before_state"] == {"status": "implemented"}


async def test_update_control_rejects_bad_status_and_unknown_control() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.update_control(
            "ctl-CC6-ACCESS-KEYS",
            status="done",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(NotFoundError):
        await service.update_control(
            "ctl-nope",
            status="implemented",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_update_control_refuses_to_flip_the_type_ii_clock() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError, match="observation"):
        await service.update_control(
            "ctl-type-ii",
            status="in_progress",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_request_report_validates_and_audits() -> None:
    service, _, audit = _service()
    created = await service.request_report(
        requester_name="Pat",
        requester_email="pat@example.com",
        organisation="Example Audit",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert created.status is ReportRequestStatus.REQUESTED
    assert audit.events[0]["action"] == "trust.report_requested"
    with pytest.raises(ValidationError):
        await service.request_report(
            requester_name="Pat",
            requester_email="not-an-email",
            organisation="Example Audit",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_report_request_transitions_and_fulfilment_refusal() -> None:
    service, _, _ = _service()
    await service.request_report(
        requester_name="Pat",
        requester_email="pat@example.com",
        organisation="Example Audit",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    updated = await service.update_report_request(
        "req-1",
        status="under_nda",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is ReportRequestStatus.UNDER_NDA
    # Fulfilling would claim a report exists. There is none.
    with pytest.raises(ValidationError, match="No SOC 2 Type II report exists"):
        await service.update_report_request(
            "req-1",
            status="fulfilled",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    # And there is no path back from requested straight to fulfilled either.
    with pytest.raises(ValidationError):
        await service.update_report_request(
            "req-1",
            status="requested",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_publish_eval_report_refuses_with_no_measured_runs() -> None:
    service, _, _ = _service(lookup=FakeLookup(runs=[]))
    with pytest.raises(ValidationError, match="No measured"):
        await service.publish_eval_report(
            engagement_id=ENGAGEMENT_ID, period="2026-Q4", actor_id=USER_ID
        )


async def test_publish_eval_report_publishes_measured_numbers() -> None:
    service, _, audit = _service()
    report = await service.publish_eval_report(
        engagement_id=ENGAGEMENT_ID, period="2026-Q4", actor_id=USER_ID
    )
    assert report.period == "2026-Q4"
    assert report.status is EvalReportStatus.PUBLISHED
    assert len(report.per_model) == 1
    row = report.per_model[0]
    assert row.model_alias == "audit-primary"
    assert row.citation_precision == 0.9
    assert row.false_positive_rate is None  # no labels in the fake run
    assert "No audit-specific public benchmark" in report.known_limits
    assert "standing evaluation set" in report.method
    assert audit.events[0]["action"] == "trust.eval_report_published"


async def test_publish_eval_report_rejects_bad_period() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError, match="YYYY-QN"):
        await service.publish_eval_report(
            engagement_id=ENGAGEMENT_ID, period="Q4-2026", actor_id=USER_ID
        )


async def test_republishing_a_period_supersedes_the_old_report() -> None:
    service, repository, _ = _service()
    first = await service.publish_eval_report(
        engagement_id=ENGAGEMENT_ID, period="2026-Q4", actor_id=USER_ID
    )
    await service.publish_eval_report(
        engagement_id=ENGAGEMENT_ID, period="2026-Q4", actor_id=USER_ID
    )
    old = await repository.get_eval_report(engagement_id=ENGAGEMENT_ID, report_id=first.id)
    assert old is not None
    assert old.status is EvalReportStatus.SUPERSEDED


async def test_get_model_cards_prefers_champion_and_reports_unmeasured() -> None:
    service, _, _ = _service()
    cards = await service.get_model_cards()
    assert [c.alias for c in cards] == ["audit-cheap", "audit-primary"]
    primary = next(c for c in cards if c.alias == "audit-primary")
    assert primary.role == "champion"
    assert primary.eval_scores is not None
    cheap = next(c for c in cards if c.alias == "audit-cheap")
    assert cheap.eval_scores is None
    assert cheap.eval_run_id is None
    assert cheap.pricing_basis == "INDEX"


async def test_get_eval_report_raises_when_missing() -> None:
    service, _, _ = _service()
    with pytest.raises(NotFoundError):
        await service.get_eval_report(engagement_id=ENGAGEMENT_ID, report_id="rep-nope")


# -- SOC 2 Type II readiness tracker (Wave E) ------------------------------


async def _drive_to_type_i_report(
    service: TrustService,
    *,
    window_start: datetime = datetime(2026, 1, 1, tzinfo=UTC),
    window_months: int = 3,
) -> None:
    """Completes steps 1–6 in order, with the observation window in the
    past (so the observation period can then complete)."""
    await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "observation-window-start",
        status="complete",
        started_at=window_start,
        observation_months=window_months,
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "evidence-collection",
        status="complete",
        evidence_link="docs/evidence-index.md",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "control-testing",
        status="complete",
        evidence_link="docs/test-results.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "exceptions-remediation",
        status="complete",
        evidence_link="docs/exception-log.md",
        notes="0 exceptions recorded.",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "type-i-report",
        status="complete",
        report_reference="Auditor Co — Type I report 2026-001, period to 2026-03-31.",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )


async def _drive_to_type_ii_report(service: TrustService) -> None:
    await _drive_to_type_i_report(service)
    await service.update_readiness_step(
        "type-ii-observation",
        status="complete",
        completed_at=datetime(2026, 4, 2, tzinfo=UTC),
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "type-ii-report",
        status="complete",
        report_reference="Auditor Co — Type II report 2026-002, period 2026-01-01 to 2026-03-31.",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )


def test_add_months_clamps_and_rolls_the_year() -> None:
    assert add_months(datetime(2026, 1, 31, tzinfo=UTC), 1) == datetime(2026, 2, 28, tzinfo=UTC)
    assert add_months(datetime(2026, 12, 15, tzinfo=UTC), 3) == datetime(2027, 3, 15, tzinfo=UTC)
    assert add_months(datetime(2026, 12, 1, tzinfo=UTC), 12) == datetime(2027, 12, 1, tzinfo=UTC)


def test_readiness_overall_status() -> None:
    assert readiness_overall_status([]) == "not_started"
    assert readiness_overall_status([_step("auditor-selection")]) == "not_started"
    in_progress = _step("auditor-selection")
    in_progress = TypeIiReadinessStep(
        **{**in_progress.__dict__, "status": ReadinessStepStatus.IN_PROGRESS}
    )
    assert readiness_overall_status([in_progress, _step("control-testing")]) == ("in_progress")
    blocked = TypeIiReadinessStep(**{**in_progress.__dict__, "status": ReadinessStepStatus.BLOCKED})
    assert readiness_overall_status([in_progress, blocked]) == "blocked"
    complete = TypeIiReadinessStep(
        **{**in_progress.__dict__, "status": ReadinessStepStatus.COMPLETE}
    )
    assert readiness_overall_status([complete]) == "complete"


async def test_readiness_tracker_starts_not_started_and_uncertified() -> None:
    service, _, _ = _service()
    tracker = await service.get_readiness_tracker()
    steps = tracker["steps"]
    assert isinstance(steps, list)
    assert [s.step_code for s in steps] == list(READINESS_STEP_ORDER)
    assert tracker["overall_status"] == "not_started"
    assert tracker["type_ii"]["certified"] is False
    assert tracker["type_ii"]["report_reference"] is None
    assert "No report, no claim" in str(tracker["type_ii"]["note"])
    coverage = tracker["evidence_coverage"]
    assert isinstance(coverage, dict)
    assert coverage["total"] == 1
    assert coverage["implemented"] == 1
    assert coverage["not_started"] == 0


async def test_update_readiness_step_validates_status_step_and_empty() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError, match="status must be"):
        await service.update_readiness_step(
            "auditor-selection",
            status="done",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(NotFoundError):
        await service.update_readiness_step(
            "no-such-step",
            status="in_progress",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(ValidationError, match="Nothing to update"):
        await service.update_readiness_step(
            "auditor-selection",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_update_readiness_step_rejects_illegal_transition() -> None:
    service, _, _ = _service()
    await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    # Completed work stays on the record — reopen it, do not erase it.
    with pytest.raises(ValidationError, match="cannot move from complete"):
        await service.update_readiness_step(
            "auditor-selection",
            status="not_started",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_auditor_selection_needs_owner_and_evidence() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError, match="requires an owner"):
        await service.update_readiness_step(
            "auditor-selection",
            status="complete",
            evidence_link="docs/engagement-letter.pdf",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(ValidationError, match="requires an evidence link"):
        await service.update_readiness_step(
            "auditor-selection",
            status="complete",
            owner="Compliance Manager",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_update_readiness_step_stamps_dates_and_audits() -> None:
    service, _, audit = _service()
    updated = await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is ReadinessStepStatus.COMPLETE
    assert updated.started_at is not None
    assert updated.completed_at is not None
    assert updated.completed_at >= updated.started_at
    assert len(audit.events) == 1
    assert audit.events[0]["action"] == "trust.readiness_step_updated"
    assert audit.events[0]["subject_type"] == "readiness_step"
    assert audit.events[0]["before_state"] == {
        "status": "not_started",
        "report_reference": None,
    }


async def test_window_start_sets_the_type_ii_clock() -> None:
    service, repository, _ = _service()
    await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    updated = await service.update_readiness_step(
        "observation-window-start",
        status="complete",
        started_at=datetime(2026, 12, 1, tzinfo=UTC),
        observation_months=6,
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is ReadinessStepStatus.COMPLETE
    assert updated.observation_months == 6
    clock = next(c for c in repository.controls if c.control_code == "SOC2-TYPE-II")
    assert clock.status is Soc2ControlStatus.IN_PROGRESS
    assert clock.observation_started_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert clock.observation_ends_at == datetime(2027, 6, 1, tzinfo=UTC)


async def test_window_start_rejects_bad_months_and_wrong_step() -> None:
    service, _, _ = _service()
    await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    with pytest.raises(ValidationError, match="3–12"):
        await service.update_readiness_step(
            "observation-window-start",
            status="complete",
            started_at=datetime(2026, 12, 1, tzinfo=UTC),
            observation_months=2,
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(ValidationError, match="requires a start date"):
        await service.update_readiness_step(
            "observation-window-start",
            status="complete",
            observation_months=6,
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(ValidationError, match="only applies to"):
        await service.update_readiness_step(
            "auditor-selection",
            observation_months=6,
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_steps_complete_in_order() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError, match="auditor-selection"):
        await service.update_readiness_step(
            "control-testing",
            status="complete",
            evidence_link="docs/test-results.pdf",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_evidence_collection_refused_while_a_control_is_not_started() -> None:
    service, repository, _ = _service()
    repository.controls.append(_control(code="CC7-VENDOR-ASSESS", status="not_started"))
    await service.update_readiness_step(
        "auditor-selection",
        status="complete",
        owner="Compliance Manager",
        evidence_link="docs/engagement-letter.pdf",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_readiness_step(
        "observation-window-start",
        status="complete",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        observation_months=3,
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    with pytest.raises(ValidationError, match="CC7-VENDOR-ASSESS"):
        await service.update_readiness_step(
            "evidence-collection",
            status="complete",
            evidence_link="docs/evidence-index.md",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    await service.update_control(
        "ctl-CC7-VENDOR-ASSESS",
        status="in_progress",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    updated = await service.update_readiness_step(
        "evidence-collection",
        status="complete",
        evidence_link="docs/evidence-index.md",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is ReadinessStepStatus.COMPLETE


async def test_observation_period_cannot_complete_before_the_window_ends() -> None:
    service, _, _ = _service()
    await _drive_to_type_i_report(
        service,
        window_start=datetime(2026, 12, 1, tzinfo=UTC),
        window_months=12,
    )
    with pytest.raises(ValidationError, match="cannot complete before the window ends"):
        await service.update_readiness_step(
            "type-ii-observation",
            status="complete",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )


async def test_type_ii_report_needs_a_reference_and_flips_the_control() -> None:
    service, repository, _ = _service()
    await _drive_to_type_i_report(service)
    await service.update_readiness_step(
        "type-ii-observation",
        status="complete",
        completed_at=datetime(2026, 4, 2, tzinfo=UTC),
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    with pytest.raises(ValidationError, match="without the auditor's Type II report"):
        await service.update_readiness_step(
            "type-ii-report",
            status="complete",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    updated = await service.update_readiness_step(
        "type-ii-report",
        status="complete",
        report_reference="Auditor Co — Type II report 2026-002, period 2026-01-01 to 2026-03-31.",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert updated.status is ReadinessStepStatus.COMPLETE
    clock = next(c for c in repository.controls if c.control_code == "SOC2-TYPE-II")
    assert clock.status is Soc2ControlStatus.IMPLEMENTED
    tracker = await service.get_readiness_tracker()
    assert tracker["overall_status"] == "complete"
    assert tracker["type_ii"]["certified"] is True
    assert "2026-002" in str(tracker["type_ii"]["report_reference"])


async def test_reopening_rules() -> None:
    service, repository, _ = _service()
    await _drive_to_type_ii_report(service)
    # A later step already records the earlier one done — reopen it first.
    with pytest.raises(ValidationError, match="before reopening type-i-report"):
        await service.update_readiness_step(
            "type-i-report",
            status="in_progress",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    reopened = await service.update_readiness_step(
        "type-ii-report",
        status="in_progress",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert reopened.status is ReadinessStepStatus.IN_PROGRESS
    assert reopened.completed_at is None
    clock = next(c for c in repository.controls if c.control_code == "SOC2-TYPE-II")
    assert clock.status is Soc2ControlStatus.IN_PROGRESS
    tracker = await service.get_readiness_tracker()
    assert tracker["type_ii"]["certified"] is False


async def test_report_fulfilment_unblocks_only_with_a_type_ii_report() -> None:
    service, _, _ = _service()
    await service.request_report(
        requester_name="Pat",
        requester_email="pat@example.com",
        organisation="Example Audit",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    await service.update_report_request(
        "req-1",
        status="under_nda",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    with pytest.raises(ValidationError, match="No SOC 2 Type II report exists"):
        await service.update_report_request(
            "req-1",
            status="fulfilled",
            actor_id=USER_ID,
            anchor_engagement_id=ENGAGEMENT_ID,
        )
    await _drive_to_type_ii_report(service)
    fulfilled = await service.update_report_request(
        "req-1",
        status="fulfilled",
        actor_id=USER_ID,
        anchor_engagement_id=ENGAGEMENT_ID,
    )
    assert fulfilled.status is ReportRequestStatus.FULFILLED
