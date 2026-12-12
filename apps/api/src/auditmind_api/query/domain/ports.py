"""Query ports — the boundary the application services talk to."""

from __future__ import annotations

from typing import Protocol

from auditmind_api.query.domain.entities import (
    CellRun,
    HybridSearchResult,
    Notebook,
    NotebookCell,
    QueryResult,
    QueryRun,
    SavedQuery,
)


class QueryExecutor(Protocol):
    """Runs one code-defined template's SQL with bound parameters. The executor —
    not the caller — is responsible for refusing anything that is not a single
    ``SELECT`` over the engagement's rows."""

    async def execute(
        self,
        *,
        engagement_id: str,
        template_key: str,
        sql: str,
        params: dict[str, object],
        limit: int,
    ) -> QueryResult: ...


class HybridSearchPort(Protocol):
    """RRF-fused hybrid search over the engagement's chunks — the notebook
    hybrid-search cell's tool. Implemented in ``infrastructure`` with the same two
    legs the retrieval context uses (full-text + pgvector cosine over the shared
    BGE embedding), fused with the same RRF formula."""

    async def search(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[HybridSearchResult]: ...


class SavedQueryRepository(Protocol):
    async def create(self, saved: SavedQuery) -> SavedQuery: ...

    async def get(self, saved_query_id: str) -> SavedQuery | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[SavedQuery]: ...

    async def update(self, saved: SavedQuery) -> SavedQuery: ...

    async def soft_delete(self, saved_query_id: str) -> None: ...


class QueryRunRepository(Protocol):
    async def create(self, run: QueryRun) -> QueryRun: ...

    async def list_for_engagement(
        self, engagement_id: str, *, limit: int = 50
    ) -> list[QueryRun]: ...


class NotebookRepository(Protocol):
    async def create(self, notebook: Notebook) -> Notebook: ...

    async def get(self, notebook_id: str) -> Notebook | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[Notebook]: ...

    async def update(self, notebook: Notebook) -> Notebook: ...

    async def soft_delete(self, notebook_id: str) -> None: ...


class CellRepository(Protocol):
    async def create(self, cell: NotebookCell) -> NotebookCell: ...

    async def get(self, cell_id: str) -> NotebookCell | None: ...

    async def list_for_notebook(self, notebook_id: str) -> list[NotebookCell]: ...

    async def update(self, cell: NotebookCell) -> NotebookCell: ...

    async def delete(self, cell_id: str) -> None: ...


class CellRunRepository(Protocol):
    async def create(self, run: CellRun) -> CellRun: ...

    async def list_for_cell(self, cell_id: str, *, limit: int = 20) -> list[CellRun]: ...
