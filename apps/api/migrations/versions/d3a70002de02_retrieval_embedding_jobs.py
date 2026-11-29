"""retrieval schema: embedding_jobs (async embedding jobs)

The asynchronous embedding-job record behind ``POST
.../documents/{id}/embeddings/jobs`` — creating a job no longer blocks on the embedding
itself; the job row tracks ``pending`` → ``running`` → ``succeeded`` / ``failed`` with the
inserted-row count and, on failure, the error message. The embedding work itself is
unchanged (the same idempotent ON CONFLICT DO NOTHING upsert into
``retrieval.chunk_embeddings``), so a re-run of an already-embedded document inserts 0 new
rows and still succeeds.

Reuses the subquery-based Row-Level Security pattern established by
``cf444e7a5393`` (``retrieval.chunk_embeddings``) — a user may act on a row if and only if
they are presently a member of that row's engagement. Grants include UPDATE as well as
SELECT/INSERT, unlike ``chunk_embeddings``: the job row's status transitions are written
by the application (the background task updates the same row it created).

Revision ID: d3a70002de02
Revises: d3a70001de01
Create Date: 2026-11-29 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70002de02"
down_revision: str | None = "d3a70001de01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

# Same subquery pattern used elsewhere — a user may act on a row if and only if they are
# presently a member of that row's engagement, checked against the actual membership table.
_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = embedding_jobs.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS retrieval")

    op.create_table(
        "embedding_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("embedded_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="retrieval",
    )
    op.create_index(
        "ix_embedding_jobs_engagement_id",
        "embedding_jobs",
        ["engagement_id"],
        schema="retrieval",
    )
    op.create_index(
        "ix_embedding_jobs_document_id",
        "embedding_jobs",
        ["document_id"],
        schema="retrieval",
    )

    # Least-privilege grants. SELECT for status polling, INSERT for job creation, UPDATE for
    # the status transitions the background task writes — no DELETE grant: jobs are a
    # permanent audit record of what was embedded, when, and whether it succeeded.
    op.execute(f"GRANT USAGE ON SCHEMA retrieval TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON retrieval.embedding_jobs TO {_APP_ROLE}")

    op.execute("ALTER TABLE retrieval.embedding_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE retrieval.embedding_jobs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY embedding_jobs_engagement_member_only ON retrieval.embedding_jobs
        USING ({_MEMBERSHIP_CHECK})
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS embedding_jobs_engagement_member_only "
        "ON retrieval.embedding_jobs"
    )
    op.drop_table("embedding_jobs", schema="retrieval")
    # The `retrieval` schema is left in place — it is where this context's tables live going
    # forward, the same restraint every prior migration's downgrade already shows toward
    # schemas.
