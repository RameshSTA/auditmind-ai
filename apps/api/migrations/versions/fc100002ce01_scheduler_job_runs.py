"""Wave C — scheduler run history.

* ``scheduler.job_runs`` — one row per scheduled-job outcome recorded by
  the scheduler entry point (``scripts/run_scheduler.py``), plus the
  retention passes. This is the run-history view the frontend shows:
  kind, engagement, status, detail/error, next run, started/finished.

``engagement_id`` is nullable only for the retention job, which enforces
retention for every engagement in one pass. The RLS policy therefore allows
rows with a null engagement (they carry no engagement data — kind, status
and error only) and otherwise requires engagement membership, the same
subquery pattern as the earlier contexts.

Revision ID: fc100002ce01
Revises: fc100001ce01
Create Date: 2026-12-03 15:45:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "fc100002ce01"
down_revision: str | None = "fc100001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS scheduler")
    op.execute("GRANT USAGE ON SCHEMA scheduler TO auditmind_app")

    op.create_table(
        "job_runs",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="scheduler",
    )
    op.create_index(
        "ix_job_runs_engagement_id", "job_runs", ["engagement_id"],
        schema="scheduler",
    )
    op.create_index("ix_job_runs_kind", "job_runs", ["kind"], schema="scheduler")
    op.execute("GRANT SELECT, INSERT, UPDATE ON scheduler.job_runs TO auditmind_app")
    op.execute("ALTER TABLE scheduler.job_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE scheduler.job_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY job_runs_engagement_member_only ON scheduler.job_runs "
        "USING ("
        "engagement_id IS NULL OR EXISTS ("
        "SELECT 1 FROM identity.engagement_members em "
        "WHERE em.engagement_id = job_runs.engagement_id "
        "AND em.user_id = current_setting('app.current_user_id', true)::uuid"
        ")"
        ")"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS job_runs_engagement_member_only ON scheduler.job_runs"
    )
    op.drop_table("job_runs", schema="scheduler")
