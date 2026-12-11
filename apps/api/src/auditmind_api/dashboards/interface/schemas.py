"""Request bodies for the dashboards context's routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DashboardWidgetInput(BaseModel):
    type: str
    title: str


class CreateDashboardRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    widgets: list[DashboardWidgetInput] = Field(min_length=1, max_length=8)


class UpdateDashboardRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    widgets: list[DashboardWidgetInput] | None = Field(default=None, max_length=8)
