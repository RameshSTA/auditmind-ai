"""agent_checkpoints schema for the durable LangGraph checkpointer + drop dead agent.checkpoints

The investigation agent's HITL pauses used to live in a process-wide ``InMemorySaver`` —
a restart wiped every paused run. The fix (``infrastructure/checkpointer.py``) is
:class:`AsyncPostgresSaver`, which creates and owns its own tables (``checkpoints``,
``checkpoint_blobs``, ``checkpoint_writes``, ``checkpoint_migrations``) in whatever
schema the connection's ``search_path`` names. This migration prepares that home:

  * ``CREATE SCHEMA agent_checkpoints`` + ``GRANT USAGE, CREATE`` to the
    least-privilege ``auditmind_app`` role. CREATE is required because the checkpointer
    itself issues the CREATE TABLEs on first use (``AsyncPostgresSaver.setup()``) —
    the migration deliberately does *not* create the checkpointer's tables, so the
    library stays the single owner of their DDL and its own migration versions.
  * No RLS on this schema: the checkpointer writes through its own ``psycopg``
    connection, outside SQLAlchemy and outside the ``app.current_user_id`` session
    variable, so no policy could apply. Isolation is by unguessable ``thread_id``
    (the run UUID) plus the membership re-check on every start/resume route — see
    ``infrastructure/checkpointer.py``'s module docstring, which states this plainly.

It also drops the old ``agent.checkpoints`` table (migration ``e1f2a3b4c5d6``). That
table was dead schema: its columns (``run_id``, ``step_name``, ``state`` JSONB) never
matched the checkpointer's own tables, and no code in either service ever inserted
into or selected from it — the ``InMemorySaver`` held state in process instead. Nothing
is lost by dropping it; keeping it would only keep misleading future readers into
thinking checkpoints live there.

Revision ID: d3a70004de04
Revises: d3a70003de03
Create Date: 2026-11-29 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70004de04"
down_revision: str | None = "d3a70003de03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"
_SCHEMA = "agent_checkpoints"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA}")
    op.execute(f"GRANT USAGE, CREATE ON SCHEMA {_SCHEMA} TO {_APP_ROLE}")
    # Dead schema (see module docstring): the LangGraph checkpointer never wrote here.
    op.execute("DROP POLICY IF EXISTS checkpoints_engagement_member_only ON agent.checkpoints")
    op.drop_table("checkpoints", schema="agent")


def downgrade() -> None:
    # Re-creates the dropped table exactly as e1f2a3b4c5d6 defined it (same column helpers,
    # FKs, grants and RLS policy) so a downgrade restores the previous schema — the table
    # stays dead either way; nothing ever wrote to it.
    op.create_table(
        "checkpoints",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "run_id", UUID(as_uuid=True), sa.ForeignKey("agent.runs.id"), nullable=False
        ),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("step_name", sa.String(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="agent",
    )
    op.create_index(
        "ix_agent_checkpoints_run_id", "checkpoints", ["run_id"], schema="agent"
    )
    op.create_index(
        "ix_agent_checkpoints_engagement_id",
        "checkpoints",
        ["engagement_id"],
        schema="agent",
    )
    op.execute(f"GRANT SELECT, INSERT ON agent.checkpoints TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.checkpoints ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.checkpoints FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY checkpoints_engagement_member_only ON agent.checkpoints
        USING (
            EXISTS (
                SELECT 1 FROM identity.engagement_members em
                WHERE em.engagement_id = checkpoints.engagement_id
                  AND em.user_id = current_setting('app.current_user_id', true)::uuid
            )
        )
        """
    )
    op.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
