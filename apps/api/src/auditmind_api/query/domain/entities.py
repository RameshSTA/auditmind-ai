"""Query + notebook domain entities.

The query editor never runs free-text SQL from the browser: it runs only
code-defined templates (``domain/templates.py``) with validated, bound parameters.
That is the whole security model of this context, and it is enforced in the
service, not trusted to the frontend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

# A cell run result is capped: a notebook must not become a multi-MB JSON blob
# because one query returned thousands of rows.
MAX_RESULT_ROWS = 100


class TemplateParamType(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"


@dataclass(frozen=True)
class TemplateParam:
    """One bindable parameter of a query template."""

    name: str
    type: TemplateParamType
    description: str
    required: bool = False
    default: object = None
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class QueryTemplate:
    """A parameterised query template — the only SQL this context ever runs."""

    key: str
    name: str
    description: str
    params: tuple[TemplateParam, ...] = ()
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueryResult:
    """The outcome of one template execution: column names + JSON-safe rows."""

    template_key: str
    columns: list[str]
    rows: list[dict[str, object]]
    row_count: int
    duration_ms: int


@dataclass(frozen=True)
class SavedQuery:
    id: str
    engagement_id: str
    template_key: str
    name: str
    params: dict[str, object] = field(default_factory=dict)
    created_by: str = ""
    created_at: datetime | None = None


@dataclass(frozen=True)
class QueryRun:
    """The audit record of one template execution."""

    id: str
    engagement_id: str
    template_key: str
    params: dict[str, object] = field(default_factory=dict)
    saved_query_id: str | None = None
    row_count: int = 0
    duration_ms: int = 0
    status: str = "succeeded"
    error: str | None = None
    run_by: str = ""
    created_at: datetime | None = None


class CellKind(StrEnum):
    MARKDOWN = "markdown"
    QUERY = "query"
    HYBRID_SEARCH = "hybrid_search"
    AGENT = "agent"
    CHART = "chart"


@dataclass(frozen=True)
class Notebook:
    id: str
    engagement_id: str
    title: str
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class NotebookCell:
    id: str
    notebook_id: str
    position: int
    kind: CellKind
    content: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class CellRun:
    """The persisted result of one cell execution — what a notebook re-opened later
    shows, so a cell's output is evidence of a run that happened, not a fresh guess."""

    id: str
    cell_id: str
    status: str = "succeeded"
    result: dict[str, object] = field(default_factory=dict)
    error: str | None = None
    duration_ms: int = 0
    run_by: str = ""
    created_at: datetime | None = None


@dataclass(frozen=True)
class HybridSearchResult:
    """One fused hybrid-search hit, with the per-leg ranks the RRF fusion used —
    the same shape the retrieval context's ``SearchResult`` carries, kept as this
    context's own entity so the query context does not import retrieval's."""

    chunk_id: str
    document_id: str
    text: str
    rank: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    fused_score: float | None = None


@dataclass(frozen=True)
class AgentCellStep:
    """One step of an agent cell's execution, rendered in the UI as
    plan → tool calls → cited evidence. The plan names the tools; each tool call
    records its real result; the evidence is the rows/chunks the tools returned —
    nothing here is a language model's paraphrase presented as a fact."""

    name: str
    detail: str
    result_summary: str
