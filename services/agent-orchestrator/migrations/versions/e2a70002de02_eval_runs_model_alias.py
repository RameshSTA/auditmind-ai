"""Wave 1 — per-model evaluation: record which model an eval run measured.

* ``agent.eval_runs.model_alias`` — the LiteLLM alias the run measured (``audit-primary``,
  a challenger alias under test, ...). Nullable: runs recorded before Wave 1 have no model
  label and report under ``"unlabelled"`` in the by-model summary. A run's aggregate already
  carries the per-model metrics (citation precision/recall, abstention rate, cost/task,
  latency p50/p95); the column is the grouping key, so per-model reporting is a query, not
  a JSON scan.

Revision ID: e2a70002de02
Revises: e2a70001de01
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2a70002de02"
down_revision: str | None = "e2a70001de01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "eval_runs",
        sa.Column("model_alias", sa.String(64), nullable=True),
        schema="agent",
    )
    # One SQL statement per op.execute() call — asyncpg refuses a prepared
    # statement containing multiple commands.
    op.execute(
        "CREATE INDEX ix_agent_eval_runs_model_alias "
        "ON agent.eval_runs (model_alias)"
    )


def downgrade() -> None:
    op.drop_column("eval_runs", "model_alias", schema="agent")
