"""Router wiring tests for the Trust Pack endpoints — the routes exist at
the right paths, the firm-level reads need membership somewhere, the edits
need Admin, the engagement eval-report routes enforce membership + role,
and the honest states (Type II not started, INDEX pricing, measured-only
publication) reach the wire. The service itself is faked; its behaviour is
covered in ``test_trust_service.py``."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    auditmind_error_handler,
)
from auditmind_api.trust.domain.entities import (
    ConstitutionPublication,
    EvalReport,
    EvalReportModelRow,
    EvalReportStatus,
    ModelCard,
    ReadinessStepStatus,
    ReportRequest,
    ReportRequestStatus,
    Soc2Control,
    Soc2ControlStatus,
    SubProcessor,
    TypeIiReadinessStep,
)
from auditmind_api.trust.interface.dependencies import get_trust_service
from auditmind_api.trust.interface.router import router as trust_router

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"


class FakeIdentityService:
    def __init__(
        self,
        role: EngagementRole = EngagementRole.AUDITOR,
        *,
        member: bool = True,
    ) -> None:
        self.role = role
        self.member = member

    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        if not self.member:
            raise AuthorizationError("Not a member of this engagement.")
        if allowed_roles is not None and self.role not in allowed_roles:
            raise AuthorizationError(f"Role {self.role.value} may not perform this action.")
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=self.role,
            granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )

    async def list_current_user_memberships(self) -> list[EngagementMembership]:
        if not self.member:
            return []
        return [
            EngagementMembership(
                engagement_id=ENGAGEMENT_ID,
                user_id=USER_ID,
                role=self.role,
                granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
            )
        ]


async def _fake_db_user() -> User:
    return User(
        id=USER_ID,
        entra_object_id="entra-1",
        display_name="Test Auditor",
        email="auditor@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


def _control() -> Soc2Control:
    return Soc2Control(
        id="ctl-1",
        criterion="CC6",
        control_code="CC6-ACCESS-KEYS",
        title="Passkey sign-in with TOTP MFA",
        description="Passkeys are the primary sign-in.",
        status=Soc2ControlStatus.IMPLEMENTED,
        evidence="Passkeys are the primary sign-in.",
        evidence_link="apps/api/src/auditmind_api/identity/",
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


def _readiness_step() -> TypeIiReadinessStep:
    return TypeIiReadinessStep(
        id="step-1",
        step_code="auditor-selection",
        title="Select the auditor",
        description="Engage a licensed audit firm.",
        status=ReadinessStepStatus.NOT_STARTED,
    )


class FakeTrustService:
    """Canned service: every method returns a fixed, honest value."""

    async def get_checklist(self) -> dict[str, object]:
        return {
            "controls": [_control(), _type_ii_control()],
            "type_ii": {
                "status": "not_started",
                "observation_started_at": None,
                "observation_ends_at": None,
                "observation_window_months": "3–12",
                "note": "A Type II report needs 3–12 months and cannot be compressed.",
            },
        }

    async def update_control(self, control_id: str, **kwargs: object) -> Soc2Control:
        control = _control()
        return Soc2Control(**{**control.__dict__, "status": Soc2ControlStatus("in_progress")})

    async def get_readiness_tracker(self) -> dict[str, object]:
        return {
            "steps": [_readiness_step()],
            "overall_status": "not_started",
            "evidence_coverage": {
                "total": 1,
                "implemented": 1,
                "in_progress": 0,
                "not_started": 0,
            },
            "type_ii": {
                "status": "not_started",
                "report_reference": None,
                "certified": False,
                "note": "No report, no claim — the tracker records the work.",
            },
        }

    async def update_readiness_step(self, step_code: str, **kwargs: object) -> TypeIiReadinessStep:
        step = _readiness_step()
        status = kwargs.get("status")
        return TypeIiReadinessStep(
            **{
                **step.__dict__,
                "status": (
                    ReadinessStepStatus(str(status))
                    if isinstance(status, str)
                    else ReadinessStepStatus.IN_PROGRESS
                ),
                "owner": (str(kwargs["owner"]) if isinstance(kwargs.get("owner"), str) else None),
            }
        )

    async def list_sub_processors(self) -> dict[str, object]:
        return {
            "sub_processors": [
                SubProcessor(
                    id="sub-1",
                    provider="Anthropic",
                    purpose="LLM inference",
                    data_handled="Redacted text",
                    trains_on_customer_data=False,
                    retention="Zero-data-retention by default.",
                    residency="Global",
                )
            ],
            "basis_note": "The signed DPA governs.",
            "isolation": {"title": "Per-tenant isolation", "statement": "RLS."},
        }

    async def get_model_cards(self) -> list[ModelCard]:
        return [
            ModelCard(
                alias="audit-primary",
                vendor_model_id="anthropic/claude-sonnet-5-5",
                provider="anthropic",
                role="champion",
                status="prod",
                residency="global",
                residency_note="Global — direct API is US/global only.",
                intended_use="Primary agentic and RAG model.",
                known_limits="No audit-specific public benchmark exists.",
                data_handling="PII is redacted before sending.",
                eval_scores={"citation_precision": 0.9},
                eval_run_id="run-1",
                index_pricing={"input_per_million": 2.0, "output_per_million": 10.0},
                pricing_source="Secondary aggregators, Nov–Dec 2026.",
                pricing_basis="INDEX",
            )
        ]

    async def get_constitution(self) -> ConstitutionPublication:
        return ConstitutionPublication(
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

    def get_automated_decisions_disclosure(self) -> dict[str, object]:
        return {
            "title": "Automated decisions — Privacy Act disclosure",
            "effective_from": "2026-12-10",
            "decision_types": [],
        }

    def get_reliance_note(self) -> dict[str, object]:
        return {
            "title": "Reliance note — ISA 240 (Revised) / ASA 240",
            "effective_from": "2026-12-15",
        }

    def get_engagement_disclosure(self, *, engagement_id: str) -> dict[str, object]:
        return {
            "engagement_id": engagement_id,
            "automated_decisions": self.get_automated_decisions_disclosure(),
            "reliance_note": self.get_reliance_note(),
            "isolation": {"title": "Per-tenant isolation", "statement": "RLS."},
        }

    async def request_report(self, **kwargs: object) -> ReportRequest:
        return ReportRequest(
            id="req-1",
            requester_name="Pat",
            requester_email="pat@example.com",
            organisation="Example Audit",
            status=ReportRequestStatus.REQUESTED,
            requested_by=USER_ID,
        )

    async def list_report_requests(self) -> list[ReportRequest]:
        return [await self.request_report()]

    async def update_report_request(self, request_id: str, **kwargs: object) -> ReportRequest:
        request = await self.request_report()
        return ReportRequest(**{**request.__dict__, "status": ReportRequestStatus.UNDER_NDA})

    async def publish_eval_report(self, **kwargs: object) -> EvalReport:
        return EvalReport(
            id="rep-1",
            engagement_id=ENGAGEMENT_ID,
            period="2026-Q4",
            method="Standing set v2, champion mode.",
            golden_set="8 questions over the sample documents.",
            known_limits="No audit-specific public benchmark exists.",
            per_model=(
                EvalReportModelRow(
                    model_alias="audit-primary",
                    run_id="run-1",
                    run_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
                    case_count=8,
                    pass_count=7,
                    citation_precision=0.9,
                    citation_recall=0.85,
                    abstention_rate=1.0,
                    canary_cases=2,
                    false_positive_rate=None,
                    cost_per_task_usd=0.02,
                    latency_p50_ms=1200.0,
                    latency_p95_ms=2400.0,
                ),
            ),
            published_by=USER_ID,
            status=EvalReportStatus.PUBLISHED,
        )

    async def list_eval_reports(self, *, engagement_id: str) -> list[EvalReport]:
        return [await self.publish_eval_report()]

    async def get_eval_report(self, *, engagement_id: str, report_id: str) -> EvalReport:
        return await self.publish_eval_report()


def _make_client(
    role: EngagementRole = EngagementRole.AUDITOR, *, member: bool = True
) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(trust_router)
    app.dependency_overrides[get_trust_service] = FakeTrustService
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(
        role, member=member
    )
    return TestClient(app, raise_server_exceptions=False)


def test_constitution_publishes_active_version() -> None:
    response = _make_client().get("/v1/trust/constitution")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert body["title"] == "Audit Constitution"
    assert "Ground every claim" in body["content"]
    assert body["principles"] == [
        "Ground every claim",
        "Abstain when unsure",
        "Never post without approval",
        "Disclose uncertainty",
        "Never fabricate a citation",
        "Protect privacy",
        "The human auditor decides",
    ]
    assert body["enforced_by"] == [
        "System prompt",
        "Judge",
        "Deterministic hooks",
        "Human sign-off",
    ]


def test_constitution_requires_membership() -> None:
    response = _make_client(member=False).get("/v1/trust/constitution")
    assert response.status_code == 403


def test_checklist_shows_type_ii_not_started() -> None:
    response = _make_client().get("/v1/trust/soc2-checklist")
    assert response.status_code == 200
    body = response.json()
    assert body["type_ii"]["status"] == "not_started"
    assert body["type_ii"]["observation_window_months"] == "3–12"
    assert "cannot be compressed" in body["type_ii"]["note"]
    codes = [c["control_code"] for c in body["controls"]]
    assert "SOC2-TYPE-II" in codes
    assert "CC6-ACCESS-KEYS" in codes


def test_checklist_requires_membership_somewhere() -> None:
    response = _make_client(member=False).get("/v1/trust/soc2-checklist")
    assert response.status_code == 403


def test_update_control_needs_admin() -> None:
    response = _make_client(EngagementRole.AUDITOR).patch(
        "/v1/trust/soc2-checklist/ctl-1", json={"status": "in_progress"}
    )
    assert response.status_code == 403
    response = _make_client(EngagementRole.ADMIN).patch(
        "/v1/trust/soc2-checklist/ctl-1", json={"status": "in_progress"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"


def test_model_cards_label_index_pricing() -> None:
    response = _make_client().get("/v1/trust/model-cards")
    assert response.status_code == 200
    card = response.json()[0]
    assert card["alias"] == "audit-primary"
    assert card["pricing_basis"] == "INDEX"
    assert card["eval_scores"] == {"citation_precision": 0.9}
    assert card["eval_run_id"] == "run-1"


def test_sub_processors_and_disclosures() -> None:
    response = _make_client().get("/v1/trust/sub-processors")
    assert response.status_code == 200
    assert response.json()["sub_processors"][0]["provider"] == "Anthropic"
    assert response.json()["sub_processors"][0]["trains_on_customer_data"] is False

    response = _make_client().get("/v1/trust/disclosures/automated-decisions")
    assert response.status_code == 200
    assert response.json()["effective_from"] == "2026-12-10"

    response = _make_client().get("/v1/trust/disclosures/reliance-note")
    assert response.status_code == 200
    assert response.json()["effective_from"] == "2026-12-15"


def test_report_requests_member_creates_admin_lists() -> None:
    response = _make_client().post(
        "/v1/trust/report-requests",
        json={
            "requester_name": "Pat",
            "requester_email": "pat@example.com",
            "organisation": "Example Audit",
        },
    )
    assert response.status_code == 201
    assert response.json()["status"] == "requested"

    response = _make_client(EngagementRole.AUDITOR).get("/v1/trust/report-requests")
    assert response.status_code == 403
    response = _make_client(EngagementRole.ADMIN).get("/v1/trust/report-requests")
    assert response.status_code == 200
    assert response.json()[0]["status"] == "requested"


def test_eval_reports_need_membership_and_approver_role_to_publish() -> None:
    response = _make_client(member=False).get(f"/v1/engagements/{ENGAGEMENT_ID}/trust/eval-reports")
    assert response.status_code == 403

    response = _make_client().get(f"/v1/engagements/{ENGAGEMENT_ID}/trust/eval-reports")
    assert response.status_code == 200
    report = response.json()[0]
    assert report["period"] == "2026-Q4"
    assert report["per_model"][0]["citation_precision"] == 0.9
    assert report["per_model"][0]["false_positive_rate"] is None
    assert "No audit-specific public benchmark" in report["known_limits"]

    response = _make_client(EngagementRole.AUDITOR).post(
        f"/v1/engagements/{ENGAGEMENT_ID}/trust/eval-reports",
        json={"period": "2026-Q4"},
    )
    assert response.status_code == 403
    response = _make_client(EngagementRole.COMPLIANCE_MANAGER).post(
        f"/v1/engagements/{ENGAGEMENT_ID}/trust/eval-reports",
        json={"period": "2026-Q4"},
    )
    assert response.status_code == 201
    assert response.json()["status"] == "published"


def test_engagement_disclosure_is_member_scoped() -> None:
    response = _make_client().get(f"/v1/engagements/{ENGAGEMENT_ID}/trust/disclosure")
    assert response.status_code == 200
    assert response.json()["engagement_id"] == ENGAGEMENT_ID
    response = _make_client(member=False).get(f"/v1/engagements/{ENGAGEMENT_ID}/trust/disclosure")
    assert response.status_code == 403


def test_readiness_tracker_shows_steps_and_uncertified() -> None:
    response = _make_client().get("/v1/trust/soc2-type-ii-readiness")
    assert response.status_code == 200
    body = response.json()
    assert body["overall_status"] == "not_started"
    assert body["type_ii"]["certified"] is False
    assert body["type_ii"]["report_reference"] is None
    assert "No report, no claim" in body["type_ii"]["note"]
    assert body["evidence_coverage"]["total"] == 1
    assert body["steps"][0]["step_code"] == "auditor-selection"
    assert body["steps"][0]["status"] == "not_started"


def test_readiness_tracker_requires_membership() -> None:
    response = _make_client(member=False).get("/v1/trust/soc2-type-ii-readiness")
    assert response.status_code == 403


def test_readiness_step_edit_needs_admin_or_compliance_manager() -> None:
    # Auditors read the tracker but do not move it.
    response = _make_client(EngagementRole.AUDITOR).patch(
        "/v1/trust/soc2-type-ii-readiness/auditor-selection",
        json={"status": "in_progress"},
    )
    assert response.status_code == 403
    response = _make_client(EngagementRole.CAE).patch(
        "/v1/trust/soc2-type-ii-readiness/auditor-selection",
        json={"status": "in_progress"},
    )
    assert response.status_code == 403
    # The Compliance Manager runs the firm's compliance work.
    response = _make_client(EngagementRole.COMPLIANCE_MANAGER).patch(
        "/v1/trust/soc2-type-ii-readiness/auditor-selection",
        json={"status": "in_progress", "owner": "Compliance Manager"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"
    assert response.json()["owner"] == "Compliance Manager"
    # And the Admin, as before.
    response = _make_client(EngagementRole.ADMIN).patch(
        "/v1/trust/soc2-type-ii-readiness/auditor-selection",
        json={"status": "blocked"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "blocked"


def test_readiness_step_patch_rejects_bad_months() -> None:
    response = _make_client(EngagementRole.ADMIN).patch(
        "/v1/trust/soc2-type-ii-readiness/observation-window-start",
        json={"observation_months": 2},
    )
    assert response.status_code == 422
