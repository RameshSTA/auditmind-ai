"""Request bodies for the Reporting context's routes.

The only Pydantic models in this codebase used for JSON request bodies rather than the RFC 7807
error envelope — kept in the interface layer, same as every other FastAPI-facing concern.
``main.py`` never accepts a raw ``dict`` body; validation happens before a route handler runs.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from auditmind_api.reporting.domain.entities import FindingSeverity


class CreateFindingRequest(BaseModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    severity: FindingSeverity
    control_id: str | None = None
    # Wave 1 cost attribution (agent-drafted findings only): the serving model alias,
    # that call's priced cost, and whether a fallback served it. Manual findings omit
    # all three.
    ai_model_alias: str | None = None
    ai_cost_usd: float | None = Field(default=None, ge=0)
    ai_fallback_used: bool = False


class AttachEvidenceRequest(BaseModel):
    chunk_id: str
    citation_text: str = Field(min_length=1)
    # Wave A — image evidence: the image document behind the citation
    # and the cited span's bounding box on its page.
    document_id: str | None = None
    bbox: dict[str, float] | None = None


class RejectFindingRequest(BaseModel):
    disposition_reason: str = Field(min_length=1)
