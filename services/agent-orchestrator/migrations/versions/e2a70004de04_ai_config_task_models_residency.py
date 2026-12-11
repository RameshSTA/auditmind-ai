"""Wave 1 — per-task models and data residency on the per-engagement AI config.

* ``ai_configs.model_rag`` / ``model_orchestration`` / ``model_classification`` /
  ``model_adjudication`` / ``model_report`` — nullable aliases chosen from the registry;
  ``NULL`` means "fall back to the task's default" (rag/orchestration/report -> primary,
  classification -> fast, adjudication -> ``audit-escalation``), so existing rows keep
  exactly the behaviour they had.
* ``ai_configs.data_residency`` — ``'standard'`` (global routing) or ``'au-only'`` (the
  Router must serve only ``au`` deployments; the gateway adapter refuses an AU-only call
  with no AU deployment — a fallback across the residency boundary is never allowed).

Revision ID: e2a70004de04
Revises: e2a70003de03
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2a70004de04"
down_revision: str | None = "e2a70003de03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in (
        "model_rag",
        "model_orchestration",
        "model_classification",
        "model_adjudication",
        "model_report",
    ):
        op.add_column(
            "ai_configs",
            sa.Column(column, sa.String(64), nullable=True),
            schema="agent",
        )
    op.add_column(
        "ai_configs",
        sa.Column(
            "data_residency",
            sa.String(16),
            nullable=False,
            server_default="standard",
        ),
        schema="agent",
    )
    op.execute(
        "ALTER TABLE agent.ai_configs "
        "ADD CONSTRAINT ai_configs_data_residency_check "
        "CHECK (data_residency IN ('standard', 'au-only'))"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE agent.ai_configs DROP CONSTRAINT ai_configs_data_residency_check"
    )
    op.drop_column("ai_configs", "data_residency", schema="agent")
    for column in (
        "model_report",
        "model_adjudication",
        "model_classification",
        "model_orchestration",
        "model_rag",
    ):
        op.drop_column("ai_configs", column, schema="agent")
