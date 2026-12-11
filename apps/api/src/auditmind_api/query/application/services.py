"""Query + notebook application services — coordination of the ports only.

No SQL, no HTTP here. The two services share one rule that defines this context:
the browser never supplies SQL. ``QueryService`` runs only code-defined templates
with validated, bound parameters; ``NotebookService`` runs cells only through
``QueryService`` and the hybrid-search port, and every cell execution is persisted
as a ``CellRun`` so a notebook re-opened later shows what actually ran.
"""

from __future__ import annotations

import csv
import io
import re
import time
import uuid
from datetime import UTC, datetime

from auditmind_api.query.domain import templates as template_registry
from auditmind_api.query.domain.entities import (
    MAX_RESULT_ROWS,
    AgentCellStep,
    CellKind,
    CellRun,
    HybridSearchResult,
    Notebook,
    NotebookCell,
    QueryResult,
    QueryRun,
    QueryTemplate,
    SavedQuery,
    TemplateParamType,
)
from auditmind_api.query.domain.ports import (
    CellRepository,
    CellRunRepository,
    HybridSearchPort,
    NotebookRepository,
    QueryExecutor,
    QueryRunRepository,
    SavedQueryRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

__all__ = ["QueryService", "NotebookService"]

_TOP_N_RE = re.compile(r"\btop\s+(\d{1,3})\b")
_ABOVE_RE = re.compile(r"\b(?:above|over|at least|>=?)\s+(\d+(?:\.\d+)?)\b")


def _validate_params(template: QueryTemplate, raw: dict[str, object]) -> dict[str, object]:
    """Binds and validates raw params against a template's declared spec. Unknown
    params fail loudly (a typo must not silently change the query), missing required
    params fail, and every value is type-checked and range-checked before it ever
    reaches SQL — the values are then passed as bound parameters, never
    interpolated."""
    known = {param.name: param for param in template.params}
    for key in raw:
        if key not in known:
            raise ValidationError(f"Unknown parameter {key!r} for template {template.key!r}.")
    bound: dict[str, object] = {}
    for param in template.params:
        value = raw.get(param.name, param.default)
        if value is None:
            if param.required:
                raise ValidationError(f"Parameter {param.name!r} is required.")
            bound[param.name] = None
            continue
        if param.type is TemplateParamType.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"Parameter {param.name!r} must be an integer.")
        elif param.type is TemplateParamType.NUMBER:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValidationError(f"Parameter {param.name!r} must be a number.")
            value = float(value)
        elif param.type is TemplateParamType.STRING:
            if not isinstance(value, str):
                raise ValidationError(f"Parameter {param.name!r} must be a string.")
        if (
            param.minimum is not None
            and isinstance(value, int | float)
            and float(value) < param.minimum
        ):
            raise ValidationError(f"Parameter {param.name!r} must be at least {param.minimum}.")
        if (
            param.maximum is not None
            and isinstance(value, int | float)
            and float(value) > param.maximum
        ):
            raise ValidationError(f"Parameter {param.name!r} must be at most {param.maximum}.")
        bound[param.name] = value
    return bound


class QueryService:
    def __init__(
        self,
        executor: QueryExecutor,
        saved_query_repository: SavedQueryRepository,
        query_run_repository: QueryRunRepository,
    ) -> None:
        self._executor = executor
        self._saved_queries = saved_query_repository
        self._query_runs = query_run_repository

    def list_templates(self) -> list[QueryTemplate]:
        return template_registry.list_templates()

    async def run_template(
        self,
        *,
        engagement_id: str,
        template_key: str,
        params: dict[str, object],
        run_by: str,
        saved_query_id: str | None = None,
    ) -> QueryResult:
        """Runs one template with validated params and records the run. A failed
        execution is recorded as a failed run and then re-raised, so the audit
        record exists even when the caller sees the error."""
        template = template_registry.get_template(template_key)
        if template is None:
            raise NotFoundError(f"Query template {template_key} not found.")
        bound = _validate_params(template, params)
        started = time.monotonic()
        try:
            result = await self._executor.execute(
                engagement_id=engagement_id,
                template_key=template_key,
                sql=template_registry.get_template_sql(template_key) or "",
                params=bound,
                limit=MAX_RESULT_ROWS,
            )
        except Exception as exc:
            await self._query_runs.create(
                QueryRun(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    template_key=template_key,
                    params=bound,
                    saved_query_id=saved_query_id,
                    row_count=0,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    status="failed",
                    error=str(exc),
                    run_by=run_by,
                )
            )
            raise
        await self._query_runs.create(
            QueryRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                template_key=template_key,
                params=bound,
                saved_query_id=saved_query_id,
                row_count=result.row_count,
                duration_ms=result.duration_ms,
                status="succeeded",
                run_by=run_by,
            )
        )
        return result

    async def ask(self, *, engagement_id: str, question: str, run_by: str) -> dict[str, object]:
        """The SQL evidence specialist's backend: routes a plain-language question to
        one template by keyword overlap, extracts ``top N`` / ``above X`` hints from
        the question when the template takes them, runs it, and returns the rows
        with the template that produced them. When no template matches, it says so
        (``routed: false``) instead of guessing — an unanswered question is better
        than an answer from the wrong data."""
        template = template_registry.route_question_to_template(question)
        if template is None:
            return {
                "routed": False,
                "template_key": None,
                "message": (
                    "No query template matches that question. Try asking about "
                    "transactions, anomalies, findings, documents, risk scores, or chunks."
                ),
            }
        params: dict[str, object] = {}
        top_match = _TOP_N_RE.search(question.lower())
        if top_match and any(p.name == "limit" for p in template.params):
            params["limit"] = int(top_match.group(1))
        above_match = _ABOVE_RE.search(question.lower())
        if above_match and any(p.name == "min_score" for p in template.params):
            params["min_score"] = float(above_match.group(1))
        result = await self.run_template(
            engagement_id=engagement_id,
            template_key=template.key,
            params=params,
            run_by=run_by,
        )
        return {
            "routed": True,
            "template_key": template.key,
            "template_name": template.name,
            "params": params,
            "columns": result.columns,
            "rows": result.rows,
            "row_count": result.row_count,
        }

    async def save_query(
        self,
        *,
        engagement_id: str,
        template_key: str,
        name: str,
        params: dict[str, object],
        created_by: str,
    ) -> SavedQuery:
        """Saves a named template invocation. The params are validated now, not at
        run time — a saved query that cannot run is a broken promise, so it is
        refused at save time."""
        template = template_registry.get_template(template_key)
        if template is None:
            raise NotFoundError(f"Query template {template_key} not found.")
        if not name.strip():
            raise ValidationError("A saved query needs a name.")
        bound = _validate_params(template, params)
        return await self._saved_queries.create(
            SavedQuery(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                template_key=template_key,
                name=name.strip(),
                params=bound,
                created_by=created_by,
            )
        )

    async def list_saved_queries(self, engagement_id: str) -> list[SavedQuery]:
        return await self._saved_queries.list_for_engagement(engagement_id)

    async def get_saved_query(self, *, saved_query_id: str, engagement_id: str) -> SavedQuery:
        saved = await self._saved_queries.get(saved_query_id)
        if saved is None or saved.engagement_id != engagement_id:
            raise NotFoundError(f"Saved query {saved_query_id} not found.")
        return saved

    async def update_saved_query(
        self,
        *,
        saved_query_id: str,
        engagement_id: str,
        name: str | None,
        params: dict[str, object] | None,
    ) -> SavedQuery:
        saved = await self.get_saved_query(
            saved_query_id=saved_query_id, engagement_id=engagement_id
        )
        template = template_registry.get_template(saved.template_key)
        assert template is not None  # a saved query always names a real template
        new_params = _validate_params(template, params) if params is not None else saved.params
        new_name = name.strip() if name is not None else saved.name
        if not new_name:
            raise ValidationError("A saved query needs a name.")
        return await self._saved_queries.update(
            SavedQuery(
                id=saved.id,
                engagement_id=saved.engagement_id,
                template_key=saved.template_key,
                name=new_name,
                params=new_params,
                created_by=saved.created_by,
                created_at=saved.created_at,
            )
        )

    async def delete_saved_query(self, *, saved_query_id: str, engagement_id: str) -> None:
        saved = await self.get_saved_query(
            saved_query_id=saved_query_id, engagement_id=engagement_id
        )
        await self._saved_queries.soft_delete(saved.id)

    async def list_history(self, engagement_id: str, *, limit: int = 50) -> list[QueryRun]:
        return await self._query_runs.list_for_engagement(engagement_id, limit=limit)

    @staticmethod
    def to_csv(result: QueryResult) -> str:
        """Renders a query result as CSV — header + rows, values stringified. Pure,
        so the export endpoint is a thin wrapper around a tested function."""
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(result.columns)
        for row in result.rows:
            writer.writerow([row.get(column, "") for column in result.columns])
        return buffer.getvalue()


class NotebookService:
    def __init__(
        self,
        notebook_repository: NotebookRepository,
        cell_repository: CellRepository,
        cell_run_repository: CellRunRepository,
        query_service: QueryService,
        hybrid_search: HybridSearchPort,
    ) -> None:
        self._notebooks = notebook_repository
        self._cells = cell_repository
        self._cell_runs = cell_run_repository
        self._queries = query_service
        self._hybrid_search = hybrid_search

    async def create_notebook(self, *, engagement_id: str, title: str, created_by: str) -> Notebook:
        if not title.strip():
            raise ValidationError("A notebook needs a title.")
        return await self._notebooks.create(
            Notebook(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                title=title.strip(),
                created_by=created_by,
            )
        )

    async def list_notebooks(self, engagement_id: str) -> list[Notebook]:
        return await self._notebooks.list_for_engagement(engagement_id)

    async def get_notebook(
        self, *, notebook_id: str, engagement_id: str
    ) -> tuple[Notebook, list[NotebookCell]]:
        notebook = await self._notebooks.get(notebook_id)
        if notebook is None or notebook.engagement_id != engagement_id:
            raise NotFoundError(f"Notebook {notebook_id} not found.")
        cells = await self._cells.list_for_notebook(notebook_id)
        return notebook, sorted(cells, key=lambda c: c.position)

    async def update_notebook(
        self, *, notebook_id: str, engagement_id: str, title: str
    ) -> Notebook:
        notebook, _ = await self.get_notebook(notebook_id=notebook_id, engagement_id=engagement_id)
        if not title.strip():
            raise ValidationError("A notebook needs a title.")
        return await self._notebooks.update(
            Notebook(
                id=notebook.id,
                engagement_id=notebook.engagement_id,
                title=title.strip(),
                created_by=notebook.created_by,
                created_at=notebook.created_at,
                updated_at=datetime.now(UTC),
            )
        )

    async def delete_notebook(self, *, notebook_id: str, engagement_id: str) -> None:
        notebook, _ = await self.get_notebook(notebook_id=notebook_id, engagement_id=engagement_id)
        await self._notebooks.soft_delete(notebook.id)

    async def add_cell(
        self, *, notebook_id: str, engagement_id: str, kind: str, content: dict[str, object]
    ) -> NotebookCell:
        notebook, cells = await self.get_notebook(
            notebook_id=notebook_id, engagement_id=engagement_id
        )
        try:
            cell_kind = CellKind(kind)
        except ValueError:
            raise ValidationError(f"Unknown cell kind {kind!r}.") from None
        position = max((c.position for c in cells), default=-1) + 1
        return await self._cells.create(
            NotebookCell(
                id=str(uuid.uuid4()),
                notebook_id=notebook.id,
                position=position,
                kind=cell_kind,
                content=content,
            )
        )

    async def update_cell(
        self,
        *,
        cell_id: str,
        engagement_id: str,
        content: dict[str, object] | None,
        kind: str | None,
    ) -> NotebookCell:
        cell, _ = await self._get_cell(cell_id=cell_id, engagement_id=engagement_id)
        new_kind = cell.kind
        if kind is not None:
            try:
                new_kind = CellKind(kind)
            except ValueError:
                raise ValidationError(f"Unknown cell kind {kind!r}.") from None
        return await self._cells.update(
            NotebookCell(
                id=cell.id,
                notebook_id=cell.notebook_id,
                position=cell.position,
                kind=new_kind,
                content=content if content is not None else cell.content,
                created_at=cell.created_at,
                updated_at=datetime.now(UTC),
            )
        )

    async def delete_cell(self, *, cell_id: str, engagement_id: str) -> None:
        cell, _ = await self._get_cell(cell_id=cell_id, engagement_id=engagement_id)
        await self._cells.delete(cell.id)

    async def list_cell_runs(
        self, *, cell_id: str, engagement_id: str, limit: int = 20
    ) -> list[CellRun]:
        await self._get_cell(cell_id=cell_id, engagement_id=engagement_id)
        return await self._cell_runs.list_for_cell(cell_id, limit=limit)

    async def _get_cell(self, *, cell_id: str, engagement_id: str) -> tuple[NotebookCell, Notebook]:
        cell = await self._cells.get(cell_id)
        if cell is None:
            raise NotFoundError(f"Notebook cell {cell_id} not found.")
        notebook = await self._notebooks.get(cell.notebook_id)
        if notebook is None or notebook.engagement_id != engagement_id:
            raise NotFoundError(f"Notebook cell {cell_id} not found.")
        return cell, notebook

    async def run_cell(self, *, cell_id: str, engagement_id: str, run_by: str) -> CellRun:
        """Runs one cell and persists the result. The dispatch is the whole cell
        model: a query cell runs a template, a hybrid-search cell runs fused
        search, an agent cell runs the plan → tool calls → cited evidence steps,
        a chart cell runs a template and returns its rows for the frontend to
        draw. A markdown cell cannot run — it is rendered, not executed. An
        execution failure is recorded as a failed run and returned (not raised),
        so the notebook shows what happened instead of losing the attempt."""
        cell, notebook = await self._get_cell(cell_id=cell_id, engagement_id=engagement_id)
        if cell.kind is CellKind.MARKDOWN:
            raise ValidationError("Markdown cells are rendered, not run.")
        started = time.monotonic()
        try:
            result = await self._execute_cell(cell=cell, engagement_id=engagement_id, run_by=run_by)
            status = "succeeded"
            error: str | None = None
        except Exception as exc:
            result = {}
            status = "failed"
            error = str(exc)
        run = await self._cell_runs.create(
            CellRun(
                id=str(uuid.uuid4()),
                cell_id=cell.id,
                status=status,
                result=result,
                error=error,
                duration_ms=int((time.monotonic() - started) * 1000),
                run_by=run_by,
            )
        )
        return run

    async def _execute_cell(
        self, *, cell: NotebookCell, engagement_id: str, run_by: str
    ) -> dict[str, object]:
        if cell.kind is CellKind.QUERY:
            template_key = cell.content.get("template_key")
            if not isinstance(template_key, str):
                raise ValidationError("A query cell needs a template_key.")
            params = cell.content.get("params")
            if params is not None and not isinstance(params, dict):
                raise ValidationError("A query cell's params must be an object.")
            result = await self._queries.run_template(
                engagement_id=engagement_id,
                template_key=template_key,
                params=dict(params or {}),
                run_by=run_by,
            )
            return {
                "kind": "query",
                "template_key": template_key,
                "columns": result.columns,
                "rows": result.rows,
                "row_count": result.row_count,
            }
        if cell.kind is CellKind.HYBRID_SEARCH:
            query = cell.content.get("q")
            if not isinstance(query, str) or not query.strip():
                raise ValidationError("A hybrid-search cell needs a query (q).")
            limit = cell.content.get("limit", 5)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 20:
                raise ValidationError("A hybrid-search cell's limit must be 1–20.")
            hits = await self._hybrid_search.search(
                engagement_id=engagement_id, query=query.strip(), limit=limit
            )
            return {
                "kind": "hybrid_search",
                "query": query.strip(),
                "results": [
                    {
                        "chunk_id": hit.chunk_id,
                        "document_id": hit.document_id,
                        "text": hit.text[:500],
                        "rank": hit.rank,
                        "keyword_rank": hit.keyword_rank,
                        "semantic_rank": hit.semantic_rank,
                        "fused_score": hit.fused_score,
                    }
                    for hit in hits
                ],
            }
        if cell.kind is CellKind.AGENT:
            question = cell.content.get("question")
            if not isinstance(question, str) or not question.strip():
                raise ValidationError("An agent cell needs a question.")
            return await self._execute_agent_cell(
                question=question.strip(), engagement_id=engagement_id, run_by=run_by
            )
        if cell.kind is CellKind.CHART:
            template_key = cell.content.get("template_key")
            if not isinstance(template_key, str):
                raise ValidationError("A chart cell needs a template_key.")
            params = cell.content.get("params")
            if params is not None and not isinstance(params, dict):
                raise ValidationError("A chart cell's params must be an object.")
            x_key = cell.content.get("x_key")
            y_key = cell.content.get("y_key")
            if not isinstance(x_key, str) or not isinstance(y_key, str):
                raise ValidationError("A chart cell needs x_key and y_key.")
            result = await self._queries.run_template(
                engagement_id=engagement_id,
                template_key=template_key,
                params=dict(params or {}),
                run_by=run_by,
            )
            if x_key not in result.columns or y_key not in result.columns:
                raise ValidationError(
                    f"Chart keys {x_key!r}/{y_key!r} are not columns of this query."
                )
            return {
                "kind": "chart",
                "template_key": template_key,
                "columns": result.columns,
                "rows": result.rows,
                "x_key": x_key,
                "y_key": y_key,
            }
        raise ValidationError(f"Unknown cell kind {cell.kind!r}.")

    async def _execute_agent_cell(
        self, *, question: str, engagement_id: str, run_by: str
    ) -> dict[str, object]:
        """An agent cell, executed deterministically: plan the tools, call them, cite
        what they returned. There is no language model in this loop — the "agent" is
        the plan → tool calls → cited evidence sequence itself, and the answer is a
        summary assembled only from the tools' real outputs, so nothing in it can
        be a hallucinated citation. A live LLM agent cell (via the
        agent-orchestrator) is future work; this cell is the honest, working
        version that runs today."""
        steps: list[AgentCellStep] = [
            AgentCellStep(
                name="plan",
                detail=(
                    "Route the question to the SQL specialist, then search the "
                    "evidence passages for corroboration."
                ),
                result_summary="Plan: run_sql_template, then hybrid_search.",
            )
        ]
        ask_result = await self._queries.ask(
            engagement_id=engagement_id, question=question, run_by=run_by
        )
        if ask_result.get("routed"):
            steps.append(
                AgentCellStep(
                    name="run_sql_template",
                    detail=f"Template {ask_result['template_key']}",
                    result_summary=(
                        f"{ask_result['row_count']} row(s) from " f"{ask_result['template_name']}."
                    ),
                )
            )
        else:
            steps.append(
                AgentCellStep(
                    name="run_sql_template",
                    detail="No template matched the question.",
                    result_summary="Skipped: no template matched.",
                )
            )
        hits: list[HybridSearchResult] = await self._hybrid_search.search(
            engagement_id=engagement_id, query=question, limit=5
        )
        steps.append(
            AgentCellStep(
                name="hybrid_search",
                detail=f"Evidence search for: {question}",
                result_summary=f"{len(hits)} passage(s) found.",
            )
        )
        answer_parts: list[str] = []
        if ask_result.get("routed"):
            rows = ask_result.get("rows")
            rows_list = rows if isinstance(rows, list) else []
            answer_parts.append(
                f"Structured data ({ask_result['template_name']}): "
                f"{ask_result['row_count']} row(s). "
                + (f"Top row: {rows_list[0]}." if rows_list else "No rows matched.")
            )
        else:
            answer_parts.append("No structured-data template matched this question.")
        if hits:
            answer_parts.append(
                "Evidence passages: "
                + "; ".join(f"[chunk:{hit.chunk_id}] {hit.text[:160]}" for hit in hits[:3])
            )
        else:
            answer_parts.append("No evidence passages were found.")
        return {
            "kind": "agent",
            "question": question,
            "steps": [
                {
                    "name": step.name,
                    "detail": step.detail,
                    "result_summary": step.result_summary,
                }
                for step in steps
            ],
            "answer": " ".join(answer_parts),
            "cited_chunks": [hit.chunk_id for hit in hits],
            "template_key": ask_result.get("template_key"),
        }
