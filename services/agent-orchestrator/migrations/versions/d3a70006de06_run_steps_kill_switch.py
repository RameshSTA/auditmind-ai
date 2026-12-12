"""Phase 7 — agent run step traces + kill-switch (``agent`` schema).

* ``agent.run_steps`` — one row per executed graph node: run, engagement,
  sequence, node name, status, timings, output *keys* (never values), error.
  Engagement-scoped with the standard member RLS policy, so a step trace is
  visible only to members of its run's engagement.
* ``agent.kill_switch_events`` — append-only kill-switch history: active
  flag, actor, reason, timestamp. Global (no engagement): halting agent work
  is a deployment-wide operator act, gated at the API layer by the Admin JWT
  role — the same ``USING (true)`` precedent as ``prompt_versions``.

Revision ID: d3a70006de06
Revises: d3a70005de05
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70006de06"
down_revision: str | None = "d3a70005de05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = run_steps.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade() -> None:
    op.create_table(
        "run_steps",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("node_name", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="succeeded"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer, nullable=True),
        sa.Column("output_keys", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("error", sa.Text, nullable=True),
        _created_at(),
        schema="agent",
    )
    op.execute(f"GRANT SELECT, INSERT ON agent.run_steps TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.run_steps ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.run_steps FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY run_steps_engagement_member_only ON agent.run_steps
        USING ({_MEMBER_CHECK})
        """
    )

    op.create_table(
        "kill_switch_events",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("actor_id", UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        _created_at(),
        schema="agent",
    )
    op.execute(f"GRANT SELECT, INSERT ON agent.kill_switch_events TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.kill_switch_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.kill_switch_events FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY kill_switch_events_global_governance_only
        ON agent.kill_switch_events USING (true)
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS kill_switch_events_global_governance_only "
        "ON agent.kill_switch_events"
    )
    op.execute(
        "DROP POLICY IF EXISTS run_steps_engagement_member_only ON agent.run_steps"
    )
    op.drop_table("kill_switch_events", schema="agent")
    op.drop_table("run_steps", schema="agent")
