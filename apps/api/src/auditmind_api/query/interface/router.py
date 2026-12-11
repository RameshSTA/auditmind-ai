"""HTTP routes for the query bounded context — parameterised-SQL templates, saved
queries, history, CSV export, and notebooks with executable cells.

The browser never supplies SQL: every run names a code-defined template and binds
validated parameters. Every mutation (runs, saved queries, notebooks, cells) is
written to the append-only audit trail.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Query, Response

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.query.application.services import NotebookService, QueryService
from auditmind_api.query.domain.entities import (
    CellRun,
    Notebook,
    NotebookCell,
    QueryRun,
    QueryTemplate,
    SavedQuery,
)
from auditmind_api.query.interface.dependencies import (
    get_audit_recorder,
    get_notebook_service,
    get_query_service,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["query"])


def _template_response(template: QueryTemplate) -> dict[str, object]:
    return {
        "key": template.key,
        "name": template.name,
        "description": template.description,
        "params": [
            {
                "name": p.name,
                "type": p.type.value,
                "description": p.description,
                "required": p.required,
                "default": p.default,
                "minimum": p.minimum,
                "maximum": p.maximum,
            }
            for p in template.params
        ],
        "keywords": list(template.keywords),
    }


def _saved_query_response(saved: SavedQuery) -> dict[str, object]:
    return {
        "id": saved.id,
        "engagement_id": saved.engagement_id,
        "template_key": saved.template_key,
        "name": saved.name,
        "params": saved.params,
        "created_by": saved.created_by,
        "created_at": saved.created_at.isoformat() if saved.created_at else None,
    }


def _query_run_response(run: QueryRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "template_key": run.template_key,
        "params": run.params,
        "saved_query_id": run.saved_query_id,
        "row_count": run.row_count,
        "duration_ms": run.duration_ms,
        "status": run.status,
        "error": run.error,
        "run_by": run.run_by,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


def _notebook_response(notebook: Notebook) -> dict[str, object]:
    return {
        "id": notebook.id,
        "engagement_id": notebook.engagement_id,
        "title": notebook.title,
        "created_by": notebook.created_by,
        "created_at": notebook.created_at.isoformat() if notebook.created_at else None,
        "updated_at": notebook.updated_at.isoformat() if notebook.updated_at else None,
    }


def _cell_response(cell: NotebookCell) -> dict[str, object]:
    return {
        "id": cell.id,
        "notebook_id": cell.notebook_id,
        "position": cell.position,
        "kind": cell.kind.value,
        "content": cell.content,
        "created_at": cell.created_at.isoformat() if cell.created_at else None,
        "updated_at": cell.updated_at.isoformat() if cell.updated_at else None,
    }


def _cell_run_response(run: CellRun) -> dict[str, object]:
    return {
        "id": run.id,
        "cell_id": run.cell_id,
        "status": run.status,
        "result": run.result,
        "error": run.error,
        "duration_ms": run.duration_ms,
        "run_by": run.run_by,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


def _require_params(body: dict[str, object]) -> dict[str, object]:
    params = body.get("params", {})
    if not isinstance(params, dict):
        raise ValidationError("params must be an object.")
    return params


# ------------------------------------------------------------------ templates


@router.get("/v1/engagements/{engagement_id}/query/templates")
async def list_templates(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> list[dict[str, object]]:
    """The query templates this engagement may run — the only SQL the editor can
    execute. Each template declares its parameters, so the editor renders a form
    instead of a free-text box."""
    return [_template_response(t) for t in query_service.list_templates()]


@router.post("/v1/engagements/{engagement_id}/query/run")
async def run_template(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Runs one template with bound parameters. The run is recorded (template,
    params, row count, duration) and audit-logged."""
    template_key = body.get("template_key")
    if not isinstance(template_key, str) or not template_key:
        raise ValidationError("template_key is required.")
    saved_query_id = body.get("saved_query_id")
    if saved_query_id is not None and not isinstance(saved_query_id, str):
        raise ValidationError("saved_query_id must be a string.")
    result = await query_service.run_template(
        engagement_id=membership.engagement_id,
        template_key=template_key,
        params=_require_params(body),
        run_by=str(user.id),
        saved_query_id=saved_query_id if isinstance(saved_query_id, str) else None,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.template_run",
        subject_type="query_template",
        subject_id=template_key,
        before_state=None,
        after_state={"row_count": result.row_count, "duration_ms": result.duration_ms},
    )
    return {
        "template_key": result.template_key,
        "columns": result.columns,
        "rows": result.rows,
        "row_count": result.row_count,
        "duration_ms": result.duration_ms,
    }


@router.post("/v1/engagements/{engagement_id}/query/ask")
async def ask_sql_specialist(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> dict[str, object]:
    """The SQL evidence specialist's endpoint: a plain-language question is routed
    to one template (or honestly not routed), run, and returned with the template
    that produced it. This is the backend the agent-orchestrator's SQL specialist
    calls via ``run_sql_template``."""
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValidationError("question is required.")
    return await query_service.ask(
        engagement_id=membership.engagement_id,
        question=question.strip(),
        run_by=str(user.id),
    )


@router.get("/v1/engagements/{engagement_id}/query/export")
async def export_query(
    template_key: str = Query(min_length=1),
    params: str = Query(default="{}"),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> Response:
    """Exports one template run as CSV. ``params`` is a JSON object in the query
    string (the export is a GET so the browser can download it directly)."""
    try:
        parsed_params = json.loads(params)
    except json.JSONDecodeError:
        raise ValidationError("params must be a JSON object.") from None
    if not isinstance(parsed_params, dict):
        raise ValidationError("params must be a JSON object.")
    result = await query_service.run_template(
        engagement_id=membership.engagement_id,
        template_key=template_key,
        params=parsed_params,
        run_by=membership.user_id,
    )
    return Response(
        content=QueryService.to_csv(result),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{template_key}.csv"'},
    )


# --------------------------------------------------------------- saved queries


@router.get("/v1/engagements/{engagement_id}/query/saved")
async def list_saved_queries(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> list[dict[str, object]]:
    saved = await query_service.list_saved_queries(membership.engagement_id)
    return [_saved_query_response(s) for s in saved]


@router.post("/v1/engagements/{engagement_id}/query/saved", status_code=201)
async def save_query(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    template_key = body.get("template_key")
    name = body.get("name")
    if not isinstance(template_key, str) or not template_key:
        raise ValidationError("template_key is required.")
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("name is required.")
    saved = await query_service.save_query(
        engagement_id=membership.engagement_id,
        template_key=template_key,
        name=name,
        params=_require_params(body),
        created_by=str(user.id),
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.saved_query_created",
        subject_type="saved_query",
        subject_id=saved.id,
        before_state=None,
        after_state={"template_key": template_key, "name": saved.name},
    )
    return _saved_query_response(saved)


@router.get("/v1/engagements/{engagement_id}/query/saved/{saved_query_id}")
async def get_saved_query(
    saved_query_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> dict[str, object]:
    saved = await query_service.get_saved_query(
        saved_query_id=saved_query_id, engagement_id=membership.engagement_id
    )
    return _saved_query_response(saved)


@router.patch("/v1/engagements/{engagement_id}/query/saved/{saved_query_id}")
async def update_saved_query(
    saved_query_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    name = body.get("name")
    params = body.get("params")
    if name is not None and not isinstance(name, str):
        raise ValidationError("name must be a string.")
    if params is not None and not isinstance(params, dict):
        raise ValidationError("params must be an object.")
    saved = await query_service.update_saved_query(
        saved_query_id=saved_query_id,
        engagement_id=membership.engagement_id,
        name=name if isinstance(name, str) else None,
        params=params if isinstance(params, dict) else None,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.saved_query_updated",
        subject_type="saved_query",
        subject_id=saved.id,
        before_state=None,
        after_state={"name": saved.name, "params": saved.params},
    )
    return _saved_query_response(saved)


@router.delete("/v1/engagements/{engagement_id}/query/saved/{saved_query_id}")
async def delete_saved_query(
    saved_query_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    await query_service.delete_saved_query(
        saved_query_id=saved_query_id, engagement_id=membership.engagement_id
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.saved_query_deleted",
        subject_type="saved_query",
        subject_id=saved_query_id,
        before_state=None,
        after_state=None,
    )
    return {"deleted": True, "id": saved_query_id}


@router.get("/v1/engagements/{engagement_id}/query/history")
async def list_query_history(
    limit: int = Query(default=50, ge=1, le=200),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    query_service: QueryService = Depends(get_query_service),
) -> list[dict[str, object]]:
    runs = await query_service.list_history(membership.engagement_id, limit=limit)
    return [_query_run_response(r) for r in runs]


# ------------------------------------------------------------------ notebooks


@router.get("/v1/engagements/{engagement_id}/notebooks")
async def list_notebooks(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
) -> list[dict[str, object]]:
    notebooks = await notebook_service.list_notebooks(membership.engagement_id)
    return [_notebook_response(n) for n in notebooks]


@router.post("/v1/engagements/{engagement_id}/notebooks", status_code=201)
async def create_notebook(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValidationError("title is required.")
    notebook = await notebook_service.create_notebook(
        engagement_id=membership.engagement_id, title=title, created_by=str(user.id)
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.notebook_created",
        subject_type="notebook",
        subject_id=notebook.id,
        before_state=None,
        after_state={"title": notebook.title},
    )
    return _notebook_response(notebook)


@router.get("/v1/engagements/{engagement_id}/notebooks/{notebook_id}")
async def get_notebook(
    notebook_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
) -> dict[str, object]:
    notebook, cells = await notebook_service.get_notebook(
        notebook_id=notebook_id, engagement_id=membership.engagement_id
    )
    return {
        **_notebook_response(notebook),
        "cells": [_cell_response(c) for c in cells],
    }


@router.patch("/v1/engagements/{engagement_id}/notebooks/{notebook_id}")
async def update_notebook(
    notebook_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValidationError("title is required.")
    notebook = await notebook_service.update_notebook(
        notebook_id=notebook_id,
        engagement_id=membership.engagement_id,
        title=title,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.notebook_updated",
        subject_type="notebook",
        subject_id=notebook.id,
        before_state=None,
        after_state={"title": notebook.title},
    )
    return _notebook_response(notebook)


@router.delete("/v1/engagements/{engagement_id}/notebooks/{notebook_id}")
async def delete_notebook(
    notebook_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    await notebook_service.delete_notebook(
        notebook_id=notebook_id, engagement_id=membership.engagement_id
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.notebook_deleted",
        subject_type="notebook",
        subject_id=notebook_id,
        before_state=None,
        after_state=None,
    )
    return {"deleted": True, "id": notebook_id}


@router.post("/v1/engagements/{engagement_id}/notebooks/{notebook_id}/cells", status_code=201)
async def add_cell(
    notebook_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    kind = body.get("kind")
    content = body.get("content", {})
    if not isinstance(kind, str) or not kind:
        raise ValidationError("kind is required.")
    if not isinstance(content, dict):
        raise ValidationError("content must be an object.")
    cell = await notebook_service.add_cell(
        notebook_id=notebook_id,
        engagement_id=membership.engagement_id,
        kind=kind,
        content=content,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.cell_added",
        subject_type="notebook_cell",
        subject_id=cell.id,
        before_state=None,
        after_state={"notebook_id": notebook_id, "kind": cell.kind.value},
    )
    return _cell_response(cell)


@router.patch("/v1/engagements/{engagement_id}/notebooks/cells/{cell_id}")
async def update_cell(
    cell_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    kind = body.get("kind")
    content = body.get("content")
    if kind is not None and not isinstance(kind, str):
        raise ValidationError("kind must be a string.")
    if content is not None and not isinstance(content, dict):
        raise ValidationError("content must be an object.")
    cell = await notebook_service.update_cell(
        cell_id=cell_id,
        engagement_id=membership.engagement_id,
        content=content if isinstance(content, dict) else None,
        kind=kind if isinstance(kind, str) else None,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.cell_updated",
        subject_type="notebook_cell",
        subject_id=cell.id,
        before_state=None,
        after_state={"kind": cell.kind.value},
    )
    return _cell_response(cell)


@router.delete("/v1/engagements/{engagement_id}/notebooks/cells/{cell_id}")
async def delete_cell(
    cell_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    await notebook_service.delete_cell(cell_id=cell_id, engagement_id=membership.engagement_id)
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.cell_deleted",
        subject_type="notebook_cell",
        subject_id=cell_id,
        before_state=None,
        after_state=None,
    )
    return {"deleted": True, "id": cell_id}


@router.post("/v1/engagements/{engagement_id}/notebooks/cells/{cell_id}/run")
async def run_cell(
    cell_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Runs one notebook cell and persists the result. An execution failure is
    recorded as a failed run and returned with ``status: failed`` — the notebook
    shows what happened instead of losing the attempt."""
    run = await notebook_service.run_cell(
        cell_id=cell_id, engagement_id=membership.engagement_id, run_by=str(user.id)
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="query.cell_run",
        subject_type="notebook_cell",
        subject_id=cell_id,
        before_state=None,
        after_state={"status": run.status, "duration_ms": run.duration_ms},
    )
    return _cell_run_response(run)


@router.get("/v1/engagements/{engagement_id}/notebooks/cells/{cell_id}/runs")
async def list_cell_runs(
    cell_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    notebook_service: NotebookService = Depends(get_notebook_service),
) -> list[dict[str, object]]:
    runs = await notebook_service.list_cell_runs(
        cell_id=cell_id, engagement_id=membership.engagement_id, limit=limit
    )
    return [_cell_run_response(r) for r in runs]
