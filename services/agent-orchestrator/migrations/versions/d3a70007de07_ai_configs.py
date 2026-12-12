"""Wave 2 item 6 — per-engagement AI config (``agent`` schema).

* ``agent.ai_configs`` — one row per engagement (``engagement_id`` is the PK):
  model choice (primary/fast aliases), retrieval depth (``top_k``), guardrail
  strictness, temperature, daily spend limit, and the eval-pending flag that
  records a settings change until the next standing-eval run completes.
  Engagement-scoped with the standard member RLS policy, so a config is
  visible only to members of its engagement. No row means the engagement runs
  on the safe defaults (``AiConfig.defaults``) — reads never fail for want
  of a row. CHECK constraints enforce the validation the service also
  applies (top_k 1-20, temperature 0-2, strictness standard/strict, budget
  positive when set), so a bad row can never be written by any path.

Revision ID: d3a70007de07
Revises: d3a70006de06
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70007de07"
down_revision: str | None = "d3a70006de06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = ai_configs.engagement_id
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
        "ai_configs",
        sa.Column("engagement_id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "model_primary", sa.String, nullable=False, server_default="primary-model"
        ),
        sa.Column(
            "model_fast", sa.String, nullable=False, server_default="fast-model"
        ),
        sa.Column("top_k", sa.Integer, nullable=False, server_default="5"),
        sa.Column(
            "guardrail_strictness",
            sa.String,
            nullable=False,
            server_default="standard",
        ),
        sa.Column(
            "temperature", sa.Float, nullable=False, server_default="0.0"
        ),
        sa.Column("daily_budget_usd", sa.Float, nullable=True),
        sa.Column(
            "eval_pending", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("last_eval_run_id", UUID(as_uuid=True), nullable=True),
        _created_at(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("top_k >= 1 AND top_k <= 20", name="ck_ai_configs_top_k"),
        sa.CheckConstraint(
            "temperature >= 0 AND temperature <= 2", name="ck_ai_configs_temperature"
        ),
        sa.CheckConstraint(
            "guardrail_strictness IN ('standard', 'strict')",
            name="ck_ai_configs_strictness",
        ),
        sa.CheckConstraint(
            "daily_budget_usd IS NULL OR daily_budget_usd > 0",
            name="ck_ai_configs_budget",
        ),
        schema="agent",
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent.ai_configs TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.ai_configs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.ai_configs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY ai_configs_engagement_member_only ON agent.ai_configs
        USING ({_MEMBER_CHECK})
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent.ai_configs")
