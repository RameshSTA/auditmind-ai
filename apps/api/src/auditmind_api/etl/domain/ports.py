"""ETL ports — the boundary the application service talks to."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from auditmind_api.etl.domain.entities import (
    LineageEdgeRecord,
    PipelineDefinition,
    PipelineRun,
)


@dataclass
class SourceSnapshot:
    """The engagement's bronze rows, projected to the columns the medallion
    SQL needs. The compat engine seeds its bronze tables from exactly these
    rows, so stage row counts are the engagement's real counts — the snapshot
    is a projection (fewer columns), not a sample."""

    documents: list[dict[str, object]] = field(default_factory=list)
    chunks: list[dict[str, object]] = field(default_factory=list)
    transactions: list[dict[str, object]] = field(default_factory=list)
    findings: list[dict[str, object]] = field(default_factory=list)


class SparkSqlStore(Protocol):
    """Loads a stored Spark SQL file by key, verbatim."""

    def sql_keys(self) -> list[str]: ...

    def load_sql(self, sql_key: str) -> str: ...


class EtlSource(Protocol):
    """Reads the engagement's real source rows for the compat engine."""

    async def snapshot(self, *, engagement_id: str) -> SourceSnapshot: ...


class EtlRepository(Protocol):
    """Persistence for the ETL context's own tables."""

    async def list_definitions(self, engagement_id: str) -> list[PipelineDefinition]: ...

    async def get_definition(self, definition_id: str) -> PipelineDefinition | None: ...

    async def get_definition_by_key(
        self, *, engagement_id: str, key: str
    ) -> PipelineDefinition | None: ...

    async def create_definition(self, definition: PipelineDefinition) -> PipelineDefinition: ...

    async def set_definition_active(self, definition_id: str, *, active: bool) -> None: ...

    async def create_run(self, run: PipelineRun) -> PipelineRun: ...

    async def update_run(self, run: PipelineRun) -> PipelineRun: ...

    async def get_run(self, run_id: str) -> PipelineRun | None: ...

    async def list_runs(
        self, *, engagement_id: str, pipeline_id: str | None, limit: int
    ) -> list[PipelineRun]: ...

    async def record_lineage_edges(self, edges: list[LineageEdgeRecord]) -> None: ...

    async def list_lineage_edges(self, engagement_id: str) -> list[LineageEdgeRecord]: ...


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
