"""Phase 2 — catalog dataset metadata, pipeline-run retention, embedding-job retries.

* ``catalog.dataset_metadata`` — per-engagement, per-dataset owner / description / tags
  (the datasets themselves are the real ``ingestion.documents``,
  ``risk.transactions`` and ``reporting.findings`` tables; this table holds only the
  human curation on top of them). Engagement-member RLS, ``FORCE`` — the same
  subquery pattern as ``cf444e7a5393``.
* ``ingestion.pipeline_runs.archived`` — retention archives runs instead of deleting
  them: the pipeline-run history is an audit record, and deleting it would destroy the
  evidence of what was ingested when. Archived runs are excluded from the default list.
* ``retrieval.embedding_jobs.retry_count`` / ``next_attempt_at`` — a failed job is
  retried with exponential backoff (2^retries minutes, capped at 60), recorded on the
  job row so the queue is inspectable instead of silent.

Revision ID: d3a70006de06
Revises: d3a70002de02
Create Date: 2026-12-02 19:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70006de06"
down_revision: str | None = "d3a70002de02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = dataset_metadata.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS catalog")

    op.create_table(
        "dataset_metadata",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("dataset_key", sa.String(), nullable=False),
        sa.Column("owner", sa.String(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("tags", JSONB, nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "engagement_id", "dataset_key", name="uq_dataset_metadata_engagement_key"
        ),
        schema="catalog",
    )
    op.create_index(
        "ix_dataset_metadata_engagement_id",
        "dataset_metadata",
        ["engagement_id"],
        schema="catalog",
    )
    op.execute("GRANT USAGE ON SCHEMA catalog TO auditmind_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON catalog.dataset_metadata TO auditmind_app"
    )
    op.execute("ALTER TABLE catalog.dataset_metadata ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.dataset_metadata FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY dataset_metadata_engagement_member_only ON catalog.dataset_metadata
        USING ({_MEMBERSHIP_CHECK})
        """
    )

    # Retention: archive, never delete.
    op.add_column(
        "pipeline_runs",
        sa.Column("archived", sa.Boolean(), nullable=False, server_default="false"),
        schema="ingestion",
    )
    op.create_index(
        "ix_pipeline_runs_archived",
        "pipeline_runs",
        ["archived"],
        schema="ingestion",
    )

    # Embedding-job retry bookkeeping.
    op.add_column(
        "embedding_jobs",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        schema="retrieval",
    )
    op.add_column(
        "embedding_jobs",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        schema="retrieval",
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS dataset_metadata_engagement_member_only "
        "ON catalog.dataset_metadata"
    )
    op.drop_table("dataset_metadata", schema="catalog")
    op.drop_index("ix_pipeline_runs_archived", table_name="pipeline_runs", schema="ingestion")
    op.drop_column("pipeline_runs", "archived", schema="ingestion")
    op.drop_column("embedding_jobs", "next_attempt_at", schema="retrieval")
    op.drop_column("embedding_jobs", "retry_count", schema="retrieval")
