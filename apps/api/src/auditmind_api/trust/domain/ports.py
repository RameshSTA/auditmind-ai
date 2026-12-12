"""Ports for the Trust Pack context — the minimal interfaces the service
needs, following the same shape as every other context's ``domain/ports.py``.

* ``TrustRepository`` — the trust schema's own tables.
* ``RegistryEvalLookup`` — read-only access to the Wave 1 registry and the
  standing eval runs, which live in the agent service's schema
  (``agent.llm_model_versions``, ``agent.eval_runs``). Like reporting's
  ``EvalSummaryLookup`` this depends on another context's *schema* only,
  never its code: the implementation is raw SQL in ``infrastructure/``.
* ``AuditTrailRecorder`` — the one thing this context needs from
  ``audit_trail``, copied in the same minimal-protocol shape as every other
  context's port.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from auditmind_api.trust.domain.entities import (
    ConstitutionPublication,
    EvalReport,
    ReadinessStepStatus,
    RegistryVersionRow,
    ReportRequest,
    Soc2Control,
    Soc2ControlStatus,
    StandingRunRow,
    SubProcessor,
    TypeIiReadinessStep,
)


class TrustRepository(Protocol):
    """The trust schema's own tables (``trust.*``)."""

    async def list_soc2_controls(self) -> list[Soc2Control]: ...

    async def get_soc2_control(self, control_id: str) -> Soc2Control | None: ...

    async def update_soc2_control(
        self,
        control_id: str,
        *,
        status: Soc2ControlStatus,
        updated_by: str | None,
    ) -> Soc2Control | None: ...

    async def set_soc2_control_observation_window(
        self,
        control_code: str,
        *,
        status: Soc2ControlStatus,
        started_at: datetime,
        ends_at: datetime,
        updated_by: str | None,
    ) -> Soc2Control | None:
        """Sets the observation window (and status) on one control row, by
        control code — the readiness tracker starting the Type II window
        is the one legitimate path to moving the Type II clock row."""

    async def list_readiness_steps(self) -> list[TypeIiReadinessStep]: ...

    async def get_readiness_step(self, step_code: str) -> TypeIiReadinessStep | None: ...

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
    ) -> TypeIiReadinessStep | None: ...

    async def list_sub_processors(self) -> list[SubProcessor]: ...

    async def create_report_request(self, *, request: ReportRequest) -> ReportRequest: ...

    async def list_report_requests(self) -> list[ReportRequest]: ...

    async def get_report_request(self, request_id: str) -> ReportRequest | None: ...

    async def update_report_request_status(
        self, request_id: str, *, status: str
    ) -> ReportRequest | None: ...

    async def create_eval_report(self, *, report: EvalReport) -> EvalReport: ...

    async def list_eval_reports(self, *, engagement_id: str) -> list[EvalReport]: ...

    async def get_eval_report(self, *, engagement_id: str, report_id: str) -> EvalReport | None: ...

    async def supersede_eval_reports(self, *, engagement_id: str, period: str) -> None: ...


class RegistryEvalLookup(Protocol):
    """Read-only projection of the agent schema's registry + eval runs."""

    async def list_registry_versions(self) -> list[RegistryVersionRow]: ...

    async def latest_champion_standing_runs(self, *, engagement_id: str) -> list[StandingRunRow]:
        """The latest completed champion-mode standing run per model alias
        for one engagement — the only runs a published report may cite."""

    async def latest_champion_standing_run(
        self, *, engagement_id: str, model_alias: str
    ) -> StandingRunRow | None: ...


class ConstitutionLookup(Protocol):
    """Read-only projection of the agent schema's constitution versions —
    the active Audit Constitution, published to buyers in the Trust
    Centre. Like ``RegistryEvalLookup`` this depends on another
    context's *schema* only, never its code: the implementation is raw
    SQL in ``infrastructure/``.
    """

    async def get_active_constitution(self) -> ConstitutionPublication | None: ...


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal
    protocol, same reasoning as every other context's."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None: ...
