"""Platform — durable background jobs.

* ``platform.jobs`` — the queue behind ``shared/jobs.py``. One row per job: which queue, the JSON
  payload, how many attempts it has used, and a lease (``locked_by`` / ``locked_until``) while a
  worker is running it. ``state`` is ``queued``, ``running``, ``done`` or ``dead``.

``dedupe_key`` is unique per queue only while the job is still ``queued`` or ``running`` (a partial
unique index), so the same logical job can be queued again once the previous one has finished.
The claim query orders by ``(run_at, created_at)`` within a queue and filters on state, so it has
a partial index on the open states.

No row-level security: jobs are infrastructure rows written and claimed by the application role,
and carry engagement identifiers inside the payload only. Do not put secrets in a payload.

Revision ID: fd200002ce01
Revises: fd200001ce01
Create Date: 2026-12-09 22:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "fd200002ce01"
down_revision: str | None = "fd200001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS platform")
    op.execute("GRANT USAGE ON SCHEMA platform TO auditmind_app")

    op.create_table(
        "jobs",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("queue", sa.String(100), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("dedupe_key", sa.String(255), nullable=True),
        sa.Column(
            "run_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("locked_by", sa.String(100), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'done', 'dead')", name="ck_jobs_state"
        ),
        schema="platform",
    )
    op.create_index(
        "ix_jobs_claim",
        "jobs",
        ["queue", "run_at", "created_at"],
        schema="platform",
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.create_index(
        "uq_jobs_dedupe_open",
        "jobs",
        ["queue", "dedupe_key"],
        unique=True,
        schema="platform",
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON platform.jobs TO auditmind_app")


def downgrade() -> None:
    op.drop_table("jobs", schema="platform")
