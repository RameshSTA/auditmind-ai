"""Postgres repository for the Trust Pack context — the only module here that
knows SQLAlchemy. IDs are UUIDs in the database and strings in the domain,
so every boundary converts explicitly (``_uuid`` / ``_str``) rather than
relying on the driver to coerce.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.trust.domain.entities import (
    READINESS_STEP_ORDER,
    EvalReport,
    EvalReportModelRow,
    EvalReportStatus,
    ReadinessStepStatus,
    ReportRequest,
    ReportRequestStatus,
    Soc2Control,
    Soc2ControlStatus,
    SubProcessor,
    TypeIiReadinessStep,
)
from auditmind_api.trust.infrastructure.models import (
    EvalReportModel,
    ReportRequestModel,
    Soc2ControlModel,
    SubProcessorModel,
    TypeIiReadinessStepModel,
)


def _uuid(value: str | UUID | None) -> UUID | None:
    if value is None:
        return None
    return value if isinstance(value, UUID) else UUID(str(value))


def _str(value: UUID | str | None) -> str | None:
    return str(value) if value is not None else None


def _control_to_entity(row: Soc2ControlModel) -> Soc2Control:
    return Soc2Control(
        id=str(row.id),
        criterion=row.criterion,
        control_code=row.control_code,
        title=row.title,
        description=row.description,
        status=Soc2ControlStatus(row.status),
        evidence=row.evidence,
        evidence_link=row.evidence_link,
        notes=row.notes,
        observation_started_at=row.observation_started_at,
        observation_ends_at=row.observation_ends_at,
        updated_by=_str(row.updated_by),
        updated_at=row.updated_at,
    )


def _step_to_entity(row: TypeIiReadinessStepModel) -> TypeIiReadinessStep:
    return TypeIiReadinessStep(
        id=str(row.id),
        step_code=row.step_code,
        title=row.title,
        description=row.description,
        status=ReadinessStepStatus(row.status),
        owner=row.owner,
        started_at=row.started_at,
        completed_at=row.completed_at,
        evidence_link=row.evidence_link,
        notes=row.notes,
        report_reference=row.report_reference,
        observation_months=row.observation_months,
        updated_by=_str(row.updated_by),
        updated_at=row.updated_at,
    )


def _processor_to_entity(row: SubProcessorModel) -> SubProcessor:
    return SubProcessor(
        id=str(row.id),
        provider=row.provider,
        purpose=row.purpose,
        data_handled=row.data_handled,
        trains_on_customer_data=row.trains_on_customer_data,
        retention=row.retention,
        residency=row.residency,
        notes=row.notes,
    )


def _request_to_entity(row: ReportRequestModel) -> ReportRequest:
    return ReportRequest(
        id=str(row.id),
        requester_name=row.requester_name,
        requester_email=row.requester_email,
        organisation=row.organisation,
        status=ReportRequestStatus(row.status),
        requested_by=_str(row.requested_by),
        notes=row.notes,
        requested_at=row.requested_at,
        fulfilled_at=row.fulfilled_at,
    )


def _row_to_dict(row: EvalReportModelRow) -> dict[str, object]:
    return {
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


def _dict_to_row(data: dict[str, object]) -> EvalReportModelRow:
    def _dt(value: object) -> datetime | None:
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return None

    def _float(value: object) -> float | None:
        return float(value) if isinstance(value, int | float) else None

    def _int(value: object) -> int | None:
        return int(value) if isinstance(value, int) else None

    return EvalReportModelRow(
        model_alias=str(data.get("model_alias", "unknown")),
        run_id=str(data["run_id"]) if data.get("run_id") else None,
        run_at=_dt(data.get("run_at")),
        case_count=_int(data.get("case_count")),
        pass_count=_int(data.get("pass_count")),
        citation_precision=_float(data.get("citation_precision")),
        citation_recall=_float(data.get("citation_recall")),
        abstention_rate=_float(data.get("abstention_rate")),
        canary_cases=_int(data.get("canary_cases")),
        false_positive_rate=_float(data.get("false_positive_rate")),
        cost_per_task_usd=_float(data.get("cost_per_task_usd")),
        latency_p50_ms=_float(data.get("latency_p50_ms")),
        latency_p95_ms=_float(data.get("latency_p95_ms")),
    )


def _report_to_entity(row: EvalReportModel) -> EvalReport:
    per_model = row.per_model if isinstance(row.per_model, list) else []
    return EvalReport(
        id=str(row.id),
        engagement_id=str(row.engagement_id),
        period=row.period,
        method=row.method,
        golden_set=row.golden_set,
        known_limits=row.known_limits,
        per_model=tuple(_dict_to_row(item) for item in per_model if isinstance(item, dict)),
        published_by=_str(row.published_by),
        status=EvalReportStatus(row.status),
        published_at=row.published_at,
    )


class PostgresTrustRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_soc2_controls(self) -> list[Soc2Control]:
        result = await self._session.execute(
            select(Soc2ControlModel).order_by(Soc2ControlModel.control_code)
        )
        return [_control_to_entity(row) for row in result.scalars().all()]

    async def get_soc2_control(self, control_id: str) -> Soc2Control | None:
        row = await self._session.get(Soc2ControlModel, _uuid(control_id))
        return _control_to_entity(row) if row is not None else None

    async def update_soc2_control(
        self,
        control_id: str,
        *,
        status: Soc2ControlStatus,
        updated_by: str | None,
    ) -> Soc2Control | None:
        row = await self._session.get(Soc2ControlModel, _uuid(control_id))
        if row is None:
            return None
        row.status = status.value
        row.updated_by = _uuid(updated_by)
        await self._session.flush()
        return _control_to_entity(row)

    async def set_soc2_control_observation_window(
        self,
        control_code: str,
        *,
        status: Soc2ControlStatus,
        started_at: datetime,
        ends_at: datetime,
        updated_by: str | None,
    ) -> Soc2Control | None:
        result = await self._session.execute(
            select(Soc2ControlModel).where(Soc2ControlModel.control_code == control_code)
        )
        row = result.scalars().first()
        if row is None:
            return None
        row.status = status.value
        row.observation_started_at = started_at
        row.observation_ends_at = ends_at
        row.updated_by = _uuid(updated_by)
        await self._session.flush()
        return _control_to_entity(row)

    async def list_readiness_steps(self) -> list[TypeIiReadinessStep]:
        result = await self._session.execute(select(TypeIiReadinessStepModel))
        rows = list(result.scalars().all())
        order = {code: index for index, code in enumerate(READINESS_STEP_ORDER)}
        rows.sort(key=lambda row: order.get(row.step_code, len(order)))
        return [_step_to_entity(row) for row in rows]

    async def get_readiness_step(self, step_code: str) -> TypeIiReadinessStep | None:
        result = await self._session.execute(
            select(TypeIiReadinessStepModel).where(TypeIiReadinessStepModel.step_code == step_code)
        )
        row = result.scalars().first()
        return _step_to_entity(row) if row is not None else None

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
        result = await self._session.execute(
            select(TypeIiReadinessStepModel).where(TypeIiReadinessStepModel.step_code == step_code)
        )
        row = result.scalars().first()
        if row is None:
            return None
        row.status = status.value
        row.owner = owner
        row.started_at = started_at
        row.completed_at = completed_at
        row.evidence_link = evidence_link
        row.notes = notes
        row.report_reference = report_reference
        row.observation_months = observation_months
        row.updated_by = _uuid(updated_by)
        await self._session.flush()
        return _step_to_entity(row)

    async def list_sub_processors(self) -> list[SubProcessor]:
        result = await self._session.execute(
            select(SubProcessorModel).order_by(SubProcessorModel.provider)
        )
        return [_processor_to_entity(row) for row in result.scalars().all()]

    async def create_report_request(self, *, request: ReportRequest) -> ReportRequest:
        row = ReportRequestModel(
            id=uuid.uuid4(),
            requester_name=request.requester_name,
            requester_email=request.requester_email,
            organisation=request.organisation,
            status=request.status.value,
            requested_by=_uuid(request.requested_by),
            notes=request.notes,
        )
        self._session.add(row)
        await self._session.flush()
        return _request_to_entity(row)

    async def list_report_requests(self) -> list[ReportRequest]:
        result = await self._session.execute(
            select(ReportRequestModel).order_by(ReportRequestModel.requested_at.desc())
        )
        return [_request_to_entity(row) for row in result.scalars().all()]

    async def get_report_request(self, request_id: str) -> ReportRequest | None:
        row = await self._session.get(ReportRequestModel, _uuid(request_id))
        return _request_to_entity(row) if row is not None else None

    async def update_report_request_status(
        self, request_id: str, *, status: str
    ) -> ReportRequest | None:
        row = await self._session.get(ReportRequestModel, _uuid(request_id))
        if row is None:
            return None
        row.status = status
        if status == ReportRequestStatus.FULFILLED.value:
            row.fulfilled_at = func.now()
        await self._session.flush()
        return _request_to_entity(row)

    async def create_eval_report(self, *, report: EvalReport) -> EvalReport:
        row = EvalReportModel(
            id=uuid.uuid4(),
            engagement_id=_uuid(report.engagement_id),
            period=report.period,
            method=report.method,
            golden_set=report.golden_set,
            known_limits=report.known_limits,
            per_model=[_row_to_dict(item) for item in report.per_model],
            published_by=_uuid(report.published_by),
            status=report.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return _report_to_entity(row)

    async def list_eval_reports(self, *, engagement_id: str) -> list[EvalReport]:
        result = await self._session.execute(
            select(EvalReportModel)
            .where(EvalReportModel.engagement_id == _uuid(engagement_id))
            .order_by(EvalReportModel.published_at.desc())
        )
        return [_report_to_entity(row) for row in result.scalars().all()]

    async def get_eval_report(self, *, engagement_id: str, report_id: str) -> EvalReport | None:
        row = await self._session.get(EvalReportModel, _uuid(report_id))
        if row is None or str(row.engagement_id) != engagement_id:
            return None
        return _report_to_entity(row)

    async def supersede_eval_reports(self, *, engagement_id: str, period: str) -> None:
        result = await self._session.execute(
            select(EvalReportModel).where(
                EvalReportModel.engagement_id == _uuid(engagement_id),
                EvalReportModel.period == period,
                EvalReportModel.status == EvalReportStatus.PUBLISHED.value,
            )
        )
        for row in result.scalars().all():
            row.status = EvalReportStatus.SUPERSEDED.value
        await self._session.flush()
