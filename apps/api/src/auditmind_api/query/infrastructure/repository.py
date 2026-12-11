"""Query repositories — Postgres adapters for the query context's own tables."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.query.domain.entities import (
    CellKind,
    CellRun,
    Notebook,
    NotebookCell,
    QueryRun,
    SavedQuery,
)
from auditmind_api.query.infrastructure.models import (
    CellRunModel,
    NotebookCellModel,
    NotebookModel,
    QueryRunModel,
    SavedQueryModel,
)


def _params(value: object) -> dict[str, object]:
    if isinstance(value, str):
        loaded = json.loads(value)
        return loaded if isinstance(loaded, dict) else {}
    return dict(value) if isinstance(value, dict) else {}


class PostgresSavedQueryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, saved: SavedQuery) -> SavedQuery:
        model = SavedQueryModel(
            id=uuid.UUID(saved.id),
            engagement_id=uuid.UUID(saved.engagement_id),
            template_key=saved.template_key,
            name=saved.name,
            params=dict(saved.params),
            created_by=uuid.UUID(saved.created_by),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_saved(model)

    async def get(self, saved_query_id: str) -> SavedQuery | None:
        result = await self._session.execute(
            select(SavedQueryModel).where(SavedQueryModel.id == saved_query_id)
        )
        model = result.scalars().first()
        return _to_saved(model) if model and model.deleted_at is None else None

    async def list_for_engagement(self, engagement_id: str) -> list[SavedQuery]:
        result = await self._session.execute(
            select(SavedQueryModel)
            .where(
                SavedQueryModel.engagement_id == engagement_id,
                SavedQueryModel.deleted_at.is_(None),
            )
            .order_by(SavedQueryModel.created_at.desc(), SavedQueryModel.id.desc())
        )
        return [_to_saved(m) for m in result.scalars().all()]

    async def update(self, saved: SavedQuery) -> SavedQuery:
        result = await self._session.execute(
            select(SavedQueryModel).where(SavedQueryModel.id == saved.id)
        )
        model = result.scalar_one()
        model.name = saved.name
        model.params = dict(saved.params)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_saved(model)

    async def soft_delete(self, saved_query_id: str) -> None:
        result = await self._session.execute(
            select(SavedQueryModel).where(SavedQueryModel.id == saved_query_id)
        )
        model = result.scalar_one()
        model.deleted_at = datetime.now(UTC)
        await self._session.flush()


class PostgresQueryRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, run: QueryRun) -> QueryRun:
        model = QueryRunModel(
            id=uuid.UUID(run.id),
            engagement_id=uuid.UUID(run.engagement_id),
            template_key=run.template_key,
            params=dict(run.params),
            saved_query_id=uuid.UUID(run.saved_query_id) if run.saved_query_id else None,
            row_count=run.row_count,
            duration_ms=run.duration_ms,
            status=run.status,
            error=run.error,
            run_by=uuid.UUID(run.run_by),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_run(model)

    async def list_for_engagement(self, engagement_id: str, *, limit: int = 50) -> list[QueryRun]:
        result = await self._session.execute(
            select(QueryRunModel)
            .where(QueryRunModel.engagement_id == engagement_id)
            .order_by(QueryRunModel.created_at.desc(), QueryRunModel.id.desc())
            .limit(limit)
        )
        return [_to_run(m) for m in result.scalars().all()]


class PostgresNotebookRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, notebook: Notebook) -> Notebook:
        model = NotebookModel(
            id=uuid.UUID(notebook.id),
            engagement_id=uuid.UUID(notebook.engagement_id),
            title=notebook.title,
            created_by=uuid.UUID(notebook.created_by),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_notebook(model)

    async def get(self, notebook_id: str) -> Notebook | None:
        result = await self._session.execute(
            select(NotebookModel).where(NotebookModel.id == notebook_id)
        )
        model = result.scalars().first()
        return _to_notebook(model) if model and model.deleted_at is None else None

    async def list_for_engagement(self, engagement_id: str) -> list[Notebook]:
        result = await self._session.execute(
            select(NotebookModel)
            .where(
                NotebookModel.engagement_id == engagement_id,
                NotebookModel.deleted_at.is_(None),
            )
            .order_by(NotebookModel.updated_at.desc(), NotebookModel.id.desc())
        )
        return [_to_notebook(m) for m in result.scalars().all()]

    async def update(self, notebook: Notebook) -> Notebook:
        result = await self._session.execute(
            select(NotebookModel).where(NotebookModel.id == notebook.id)
        )
        model = result.scalar_one()
        model.title = notebook.title
        await self._session.flush()
        await self._session.refresh(model)
        return _to_notebook(model)

    async def soft_delete(self, notebook_id: str) -> None:
        result = await self._session.execute(
            select(NotebookModel).where(NotebookModel.id == notebook_id)
        )
        model = result.scalar_one()
        model.deleted_at = datetime.now(UTC)
        await self._session.flush()


class PostgresCellRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, cell: NotebookCell) -> NotebookCell:
        model = NotebookCellModel(
            id=uuid.UUID(cell.id),
            notebook_id=uuid.UUID(cell.notebook_id),
            position=cell.position,
            kind=cell.kind.value,
            content=dict(cell.content),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_cell(model)

    async def get(self, cell_id: str) -> NotebookCell | None:
        result = await self._session.execute(
            select(NotebookCellModel).where(NotebookCellModel.id == cell_id)
        )
        model = result.scalars().first()
        return _to_cell(model) if model else None

    async def list_for_notebook(self, notebook_id: str) -> list[NotebookCell]:
        result = await self._session.execute(
            select(NotebookCellModel)
            .where(NotebookCellModel.notebook_id == notebook_id)
            .order_by(NotebookCellModel.position.asc(), NotebookCellModel.id.asc())
        )
        return [_to_cell(m) for m in result.scalars().all()]

    async def update(self, cell: NotebookCell) -> NotebookCell:
        result = await self._session.execute(
            select(NotebookCellModel).where(NotebookCellModel.id == cell.id)
        )
        model = result.scalar_one()
        model.position = cell.position
        model.kind = cell.kind.value
        model.content = dict(cell.content)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_cell(model)

    async def delete(self, cell_id: str) -> None:
        result = await self._session.execute(
            select(NotebookCellModel).where(NotebookCellModel.id == cell_id)
        )
        model = result.scalars().first()
        if model is not None:
            await self._session.delete(model)
            await self._session.flush()


class PostgresCellRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, run: CellRun) -> CellRun:
        model = CellRunModel(
            id=uuid.UUID(run.id),
            cell_id=uuid.UUID(run.cell_id),
            status=run.status,
            result=dict(run.result),
            error=run.error,
            duration_ms=run.duration_ms,
            run_by=uuid.UUID(run.run_by),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_cell_run(model)

    async def list_for_cell(self, cell_id: str, *, limit: int = 20) -> list[CellRun]:
        result = await self._session.execute(
            select(CellRunModel)
            .where(CellRunModel.cell_id == cell_id)
            .order_by(CellRunModel.created_at.desc(), CellRunModel.id.desc())
            .limit(limit)
        )
        return [_to_cell_run(m) for m in result.scalars().all()]


def _to_saved(model: SavedQueryModel) -> SavedQuery:
    return SavedQuery(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        template_key=model.template_key,
        name=model.name,
        params=_params(model.params),
        created_by=str(model.created_by),
        created_at=model.created_at,
    )


def _to_run(model: QueryRunModel) -> QueryRun:
    return QueryRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        template_key=model.template_key,
        params=_params(model.params),
        saved_query_id=str(model.saved_query_id) if model.saved_query_id else None,
        row_count=model.row_count,
        duration_ms=model.duration_ms,
        status=model.status,
        error=model.error,
        run_by=str(model.run_by),
        created_at=model.created_at,
    )


def _to_notebook(model: NotebookModel) -> Notebook:
    return Notebook(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        title=model.title,
        created_by=str(model.created_by),
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_cell(model: NotebookCellModel) -> NotebookCell:
    return NotebookCell(
        id=str(model.id),
        notebook_id=str(model.notebook_id),
        position=model.position,
        kind=CellKind(model.kind),
        content=_params(model.content),
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_cell_run(model: CellRunModel) -> CellRun:
    return CellRun(
        id=str(model.id),
        cell_id=str(model.cell_id),
        status=model.status,
        result=_params(model.result),
        error=model.error,
        duration_ms=model.duration_ms,
        run_by=str(model.run_by),
        created_at=model.created_at,
    )
