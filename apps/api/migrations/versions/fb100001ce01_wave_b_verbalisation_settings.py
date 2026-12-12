"""Wave B — per-engagement LLM verbalisation toggle for anomaly explanations.

Revision ID: fb100001ce01
Revises: fa100001ce01
Create Date: 2026-12-03

One table in the existing ``risk`` schema:

* ``risk.verbalisation_settings`` — one row per engagement: whether the LLM
  verbalisation leg (Wave B) is enabled for that engagement's anomaly
  explanations, who enabled it and when, and whether a standing-eval
  re-run is pending since the setting last changed. Default off: no row
  means disabled, and an explicit row with ``llm_verbalisation_enabled``
  false means the same — the LLM leg is never on by accident. Every change
  sets ``eval_pending`` true, so the published eval numbers are always
  flagged as predating the current settings until a standing eval re-runs
  (the same flag ``agent.ai_configs`` carries for the same reason).

RLS is the standard engagement-member policy; the app role gets
SELECT/INSERT/UPDATE (the upsert path only), no delete. One SQL statement
per ``op.execute()`` call — asyncpg refuses multi-statement prepared calls
(see d3a70008de08).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "fb100001ce01"
down_revision: str | None = "fa100001ce01"
branch_labels: str | None = None
depends_on: str | None = None

_APP_ROLE = "auditmind_app"

_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = risk.verbalisation_settings.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.create_table(
        "verbalisation_settings",
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            primary_key=True,
        ),
        sa.Column(
            "llm_verbalisation_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("enabled_by", UUID(as_uuid=True), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "eval_pending",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        schema="risk",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON risk.verbalisation_settings TO auditmind_app")
    op.execute("ALTER TABLE risk.verbalisation_settings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE risk.verbalisation_settings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY verbalisation_settings_engagement_member_only "
        "ON risk.verbalisation_settings "
        f"USING ({_MEMBER_CHECK})"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS verbalisation_settings_engagement_member_only "
        "ON risk.verbalisation_settings"
    )
    op.drop_table("verbalisation_settings", schema="risk")
