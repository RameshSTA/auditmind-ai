"""Request bodies for the Knowledge Graph context's routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class GraphTestEmployeeEntry(BaseModel):
    """One row of the employee roster supplied with a graph-test run — the
    roster test (a) matches against. When omitted, the run uses the demo
    roster; pass an explicit empty list to run with no roster."""

    name: str = Field(min_length=1, max_length=200)
    bank_account: str = Field(min_length=1, max_length=100)


class RunGraphTestsRequest(BaseModel):
    """Runs the three pre-built graph tests. ``create_findings`` turns every
    exception into a draft finding (graph path inside the description);
    without it the exceptions are returned with their suggested finding text
    for the caller to create. ``employees`` optionally supplies the roster."""

    create_findings: bool = False
    employees: list[GraphTestEmployeeEntry] | None = None
