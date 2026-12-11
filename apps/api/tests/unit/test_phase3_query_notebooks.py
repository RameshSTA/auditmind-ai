"""Unit tests for Phase 3 — query templates, saved queries, history, the SQL
specialist's ``ask`` routing, RRF fusion, and notebook cells. All against
in-memory fakes, no database."""

from __future__ import annotations

import pytest

from auditmind_api.query.application.services import NotebookService, QueryService
from auditmind_api.query.domain import templates as template_registry
from auditmind_api.query.domain.entities import (
    CellRun,
    HybridSearchResult,
    Notebook,
    NotebookCell,
    QueryResult,
    QueryRun,
    SavedQuery,
)
from auditmind_api.query.domain.fusion import fuse_rankings
from auditmind_api.shared.errors import NotFoundError, ValidationError

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER = "22222222-2222-2222-2222-222222222222"


# ---------------------------------------------------------------------- fakes


class FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.results: dict[str, QueryResult] = {}
        self.should_fail: Exception | None = None

    async def execute(
        self,
        *,
        engagement_id: str,
        template_key: str,
        sql: str,
        params: dict[str, object],
        limit: int,
    ) -> QueryResult:
        self.calls.append(
            {"engagement_id": engagement_id, "template_key": template_key, "params": params}
        )
        if self.should_fail is not None:
            raise self.should_fail
        return self.results.get(
            template_key,
            QueryResult(
                template_key=template_key,
                columns=["status", "n"],
                rows=[{"status": "open", "n": 3}],
                row_count=1,
                duration_ms=5,
            ),
        )


class FakeSavedQueryRepository:
    def __init__(self) -> None:
        self.rows: dict[str, SavedQuery] = {}

    async def create(self, saved: SavedQuery) -> SavedQuery:
        self.rows[saved.id] = saved
        return saved

    async def get(self, saved_query_id: str) -> SavedQuery | None:
        return self.rows.get(saved_query_id)

    async def list_for_engagement(self, engagement_id: str) -> list[SavedQuery]:
        return [s for s in self.rows.values() if s.engagement_id == engagement_id]

    async def update(self, saved: SavedQuery) -> SavedQuery:
        self.rows[saved.id] = saved
        return saved

    async def soft_delete(self, saved_query_id: str) -> None:
        self.rows.pop(saved_query_id, None)


class FakeQueryRunRepository:
    def __init__(self) -> None:
        self.runs: list[QueryRun] = []

    async def create(self, run: QueryRun) -> QueryRun:
        self.runs.append(run)
        return run

    async def list_for_engagement(self, engagement_id: str, *, limit: int = 50) -> list[QueryRun]:
        return [r for r in self.runs if r.engagement_id == engagement_id][:limit]


class FakeNotebookRepository:
    def __init__(self) -> None:
        self.rows: dict[str, Notebook] = {}

    async def create(self, notebook: Notebook) -> Notebook:
        self.rows[notebook.id] = notebook
        return notebook

    async def get(self, notebook_id: str) -> Notebook | None:
        return self.rows.get(notebook_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Notebook]:
        return [n for n in self.rows.values() if n.engagement_id == engagement_id]

    async def update(self, notebook: Notebook) -> Notebook:
        self.rows[notebook.id] = notebook
        return notebook

    async def soft_delete(self, notebook_id: str) -> None:
        self.rows.pop(notebook_id, None)


class FakeCellRepository:
    def __init__(self) -> None:
        self.rows: dict[str, NotebookCell] = {}

    async def create(self, cell: NotebookCell) -> NotebookCell:
        self.rows[cell.id] = cell
        return cell

    async def get(self, cell_id: str) -> NotebookCell | None:
        return self.rows.get(cell_id)

    async def list_for_notebook(self, notebook_id: str) -> list[NotebookCell]:
        return [c for c in self.rows.values() if c.notebook_id == notebook_id]

    async def update(self, cell: NotebookCell) -> NotebookCell:
        self.rows[cell.id] = cell
        return cell

    async def delete(self, cell_id: str) -> None:
        self.rows.pop(cell_id, None)


class FakeCellRunRepository:
    def __init__(self) -> None:
        self.runs: list[CellRun] = []

    async def create(self, run: CellRun) -> CellRun:
        self.runs.append(run)
        return run

    async def list_for_cell(self, cell_id: str, *, limit: int = 20) -> list[CellRun]:
        return [r for r in self.runs if r.cell_id == cell_id][:limit]


class FakeHybridSearch:
    def __init__(self) -> None:
        self.hits: list[HybridSearchResult] = []
        self.queries: list[str] = []

    async def search(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[HybridSearchResult]:
        self.queries.append(query)
        return self.hits[:limit]


def make_query_service() -> tuple[QueryService, FakeExecutor, FakeQueryRunRepository]:
    executor = FakeExecutor()
    runs = FakeQueryRunRepository()
    service = QueryService(executor, FakeSavedQueryRepository(), runs)
    return service, executor, runs


def make_notebook_service() -> tuple[NotebookService, QueryService, FakeExecutor, FakeHybridSearch]:
    query_service, executor, _ = make_query_service()
    hybrid = FakeHybridSearch()
    service = NotebookService(
        FakeNotebookRepository(),
        FakeCellRepository(),
        FakeCellRunRepository(),
        query_service,
        hybrid,
    )
    return service, query_service, executor, hybrid


# ------------------------------------------------------------ template safety


def test_every_template_is_a_single_select() -> None:
    for template in template_registry.list_templates():
        sql = template_registry.get_template_sql(template.key)
        assert sql is not None
        assert sql.strip().upper().startswith("SELECT")
        assert ";" not in sql
        assert ":engagement_id" in sql


def test_route_question_returns_none_when_nothing_matches() -> None:
    assert template_registry.route_question_to_template("what is the weather?") is None
    assert template_registry.route_question_to_template("show me anomalies by severity") is not None


# ------------------------------------------------------------- param binding


async def test_run_applies_defaults_for_omitted_params() -> None:
    service, executor, _ = make_query_service()
    await service.run_template(
        engagement_id=_ENGAGEMENT,
        template_key="top_risk_transactions",
        params={},
        run_by="user-1",
    )
    assert executor.calls[0]["params"] == {"min_score": 50.0, "limit": 10}


async def test_run_rejects_unknown_params() -> None:
    service, _, _ = make_query_service()
    with pytest.raises(ValidationError, match="Unknown parameter"):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="anomalies_by_severity",
            params={"bogus": "x"},
            run_by="user-1",
        )


async def test_run_rejects_wrong_types_and_out_of_range_values() -> None:
    service, _, _ = make_query_service()
    with pytest.raises(ValidationError, match="must be an integer"):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="top_risk_transactions",
            params={"limit": "ten"},
            run_by="user-1",
        )
    with pytest.raises(ValidationError, match="at most 100"):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="top_risk_transactions",
            params={"limit": 500},
            run_by="user-1",
        )
    with pytest.raises(ValidationError, match="at least 0"):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="top_risk_transactions",
            params={"min_score": -1.0},
            run_by="user-1",
        )


async def test_run_unknown_template_404s() -> None:
    service, _, _ = make_query_service()
    with pytest.raises(NotFoundError):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="drop_table",
            params={},
            run_by="user-1",
        )


async def test_run_records_success_and_failure() -> None:
    service, executor, runs = make_query_service()
    await service.run_template(
        engagement_id=_ENGAGEMENT,
        template_key="findings_by_status",
        params={},
        run_by="user-1",
    )
    assert len(runs.runs) == 1
    assert runs.runs[0].status == "succeeded"
    assert runs.runs[0].row_count == 1

    executor.should_fail = RuntimeError("database down")
    with pytest.raises(RuntimeError, match="database down"):
        await service.run_template(
            engagement_id=_ENGAGEMENT,
            template_key="findings_by_status",
            params={},
            run_by="user-1",
        )
    assert len(runs.runs) == 2
    assert runs.runs[1].status == "failed"
    assert runs.runs[1].error == "database down"


# ------------------------------------------------------------------ ask (SQL)


async def test_ask_routes_and_runs_the_matching_template() -> None:
    service, executor, _ = make_query_service()
    result = await service.ask(
        engagement_id=_ENGAGEMENT,
        question="Show me the top 5 riskiest transactions",
        run_by="user-1",
    )
    assert result["routed"] is True
    assert result["template_key"] == "top_risk_transactions"
    assert executor.calls[0]["params"]["limit"] == 5
    assert result["row_count"] == 1


async def test_ask_extracts_min_score_from_the_question() -> None:
    service, executor, _ = make_query_service()
    result = await service.ask(
        engagement_id=_ENGAGEMENT,
        question="Which transactions score above 80?",
        run_by="user-1",
    )
    assert result["template_key"] == "top_risk_transactions"
    assert executor.calls[0]["params"]["min_score"] == 80.0


async def test_ask_says_so_when_nothing_matches() -> None:
    service, _, _ = make_query_service()
    result = await service.ask(
        engagement_id=_ENGAGEMENT, question="What is the weather?", run_by="user-1"
    )
    assert result["routed"] is False
    assert result["template_key"] is None


# ------------------------------------------------------------- saved queries


async def test_save_query_validates_params_at_save_time() -> None:
    service, _, _ = make_query_service()
    with pytest.raises(ValidationError):
        await service.save_query(
            engagement_id=_ENGAGEMENT,
            template_key="top_risk_transactions",
            name="Bad",
            params={"limit": 999},
            created_by="user-1",
        )


async def test_saved_query_crud_is_engagement_scoped() -> None:
    service, _, _ = make_query_service()
    saved = await service.save_query(
        engagement_id=_ENGAGEMENT,
        template_key="findings_by_status",
        name="Findings",
        params={},
        created_by="user-1",
    )
    assert saved.name == "Findings"
    with pytest.raises(NotFoundError):
        await service.get_saved_query(saved_query_id=saved.id, engagement_id=_OTHER)
    updated = await service.update_saved_query(
        saved_query_id=saved.id,
        engagement_id=_ENGAGEMENT,
        name="Findings v2",
        params=None,
    )
    assert updated.name == "Findings v2"
    assert updated.params == {}
    await service.delete_saved_query(saved_query_id=saved.id, engagement_id=_ENGAGEMENT)
    with pytest.raises(NotFoundError):
        await service.get_saved_query(saved_query_id=saved.id, engagement_id=_ENGAGEMENT)


def test_to_csv_renders_header_and_rows() -> None:
    result = QueryResult(
        template_key="t",
        columns=["status", "n"],
        rows=[{"status": "open", "n": 3}, {"status": "closed", "n": 1}],
        row_count=2,
        duration_ms=1,
    )
    csv_text = QueryService.to_csv(result)
    assert csv_text.splitlines()[0] == "status,n"
    assert "open,3" in csv_text


# ------------------------------------------------------------------ RRF fusion


def _hit(chunk_id: str) -> HybridSearchResult:
    return HybridSearchResult(chunk_id=chunk_id, document_id="d1", text="t", rank=0.0)


def test_fusion_ranks_a_chunk_in_both_legs_first() -> None:
    fused = fuse_rankings([_hit("a"), _hit("b")], [_hit("b"), _hit("c")])
    assert [h.chunk_id for h in fused] == ["b", "a", "c"]
    assert fused[0].keyword_rank == 2
    assert fused[0].semantic_rank == 1
    assert fused[0].fused_score is not None


def test_fusion_respects_limit_and_empty_legs() -> None:
    assert fuse_rankings([], []) == []
    fused = fuse_rankings([_hit("a"), _hit("b"), _hit("c")], [], limit=2)
    assert len(fused) == 2


# ------------------------------------------------------------------- notebooks


async def test_notebook_query_cell_runs_its_template() -> None:
    service, _, executor, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="Q4 review", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="query",
        content={"template_key": "findings_by_status", "params": {}},
    )
    assert cell.position == 0
    run = await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")
    assert run.status == "succeeded"
    assert run.result["kind"] == "query"
    assert run.result["row_count"] == 1
    assert executor.calls[0]["template_key"] == "findings_by_status"


async def test_notebook_rejects_unknown_cell_kind() -> None:
    service, _, _, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    with pytest.raises(ValidationError, match="Unknown cell kind"):
        await service.add_cell(
            notebook_id=notebook.id,
            engagement_id=_ENGAGEMENT,
            kind="video",
            content={},
        )


async def test_notebook_markdown_cell_cannot_run() -> None:
    service, _, _, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="markdown",
        content={"text": "# Hello"},
    )
    with pytest.raises(ValidationError, match="rendered, not run"):
        await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")


async def test_notebook_hybrid_search_cell_returns_fused_hits() -> None:
    service, _, _, hybrid = make_notebook_service()
    hybrid.hits = [
        HybridSearchResult(
            chunk_id="c1",
            document_id="d1",
            text="invoice 123",
            rank=0.03,
            keyword_rank=1,
            semantic_rank=2,
            fused_score=0.03,
        )
    ]
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="hybrid_search",
        content={"q": "invoice 123", "limit": 5},
    )
    run = await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")
    assert run.status == "succeeded"
    assert run.result["kind"] == "hybrid_search"
    assert run.result["results"][0]["chunk_id"] == "c1"
    assert hybrid.queries == ["invoice 123"]


async def test_notebook_agent_cell_renders_plan_tool_calls_and_evidence() -> None:
    service, _, _, hybrid = make_notebook_service()
    hybrid.hits = [
        HybridSearchResult(chunk_id="c9", document_id="d1", text="duplicate payment", rank=0.03)
    ]
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="agent",
        content={"question": "Show me anomalies by severity"},
    )
    run = await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")
    assert run.status == "succeeded"
    steps = run.result["steps"]
    assert [s["name"] for s in steps] == ["plan", "run_sql_template", "hybrid_search"]
    assert "anomalies_by_severity" in steps[1]["detail"]
    assert run.result["cited_chunks"] == ["c9"]
    assert "duplicate payment" in run.result["answer"]


async def test_notebook_agent_cell_without_a_matching_template_says_so() -> None:
    service, _, _, hybrid = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="agent",
        content={"question": "What is the weather?"},
    )
    run = await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")
    assert run.status == "succeeded"
    assert "No structured-data template matched" in run.result["answer"]
    assert run.result["template_key"] is None


async def test_notebook_chart_cell_with_bad_keys_records_a_failed_run() -> None:
    service, _, _, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="chart",
        content={"template_key": "findings_by_status", "params": {}, "x_key": "nope", "y_key": "n"},
    )
    run = await service.run_cell(cell_id=cell.id, engagement_id=_ENGAGEMENT, run_by="user-1")
    assert run.status == "failed"
    assert "not columns" in (run.error or "")


async def test_notebook_cell_run_is_engagement_scoped() -> None:
    service, _, _, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    cell = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="query",
        content={"template_key": "findings_by_status", "params": {}},
    )
    with pytest.raises(NotFoundError):
        await service.run_cell(cell_id=cell.id, engagement_id=_OTHER, run_by="user-1")


async def test_notebook_crud_and_cell_positions() -> None:
    service, _, _, _ = make_notebook_service()
    notebook = await service.create_notebook(
        engagement_id=_ENGAGEMENT, title="N", created_by="user-1"
    )
    first = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="markdown",
        content={"text": "intro"},
    )
    second = await service.add_cell(
        notebook_id=notebook.id,
        engagement_id=_ENGAGEMENT,
        kind="query",
        content={"template_key": "findings_by_status"},
    )
    assert (first.position, second.position) == (0, 1)
    _, cells = await service.get_notebook(notebook_id=notebook.id, engagement_id=_ENGAGEMENT)
    assert [c.id for c in cells] == [first.id, second.id]
    await service.delete_cell(cell_id=first.id, engagement_id=_ENGAGEMENT)
    _, cells = await service.get_notebook(notebook_id=notebook.id, engagement_id=_ENGAGEMENT)
    assert [c.id for c in cells] == [second.id]
    await service.delete_notebook(notebook_id=notebook.id, engagement_id=_ENGAGEMENT)
    with pytest.raises(NotFoundError):
        await service.get_notebook(notebook_id=notebook.id, engagement_id=_ENGAGEMENT)
