"""agent.llm_usage — persisted LLM usage ledger (roadmap step 6, Phase 0).

One append-only row per completed LLM call (Ray router calls and graph
node calls alike): model alias, token counts, wall-clock latency, cost in USD
when the caller supplied prices (``NULL`` = unpriced, never zero — zero would
claim the call was free), the engagement and user the call was made for, and
when it happened.

Tenancy: the standard engagement-membership RLS policy (same subquery every
other engagement-scoped ``agent.*`` table uses) — a user sees usage rows iff
they are presently a member of that engagement. Grants are SELECT + INSERT
only: a usage row is a measurement, never edited after the fact.

Prices are caller-supplied config, never hardcoded provider prices — the
repository stores whatever cost the service computed from the prices it was
given, or NULL. See ``application/llm_usage.py`` for why.

Revision ID: d3a70005de05
Revises: d3a70004de04
Create Date: 2026-12-02 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70005de05"
down_revision: str | None = "d3a70004de04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

# The same membership subquery every engagement-scoped agent.* table's policy uses
# (e1f2a3b4c5d6), applied to agent.llm_usage's own denormalized engagement_id.
_MEMBERSHIP_CHECK = """
EXISTS (
    SELECT 1 FROM identity.engagement_members em
    WHERE em.engagement_id = llm_usage.engagement_id
    AND em.user_id = current_setting('app.current_user_id', true)::uuid
)
"""


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        sa.Column("model_alias", sa.String(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        # NULL = unpriced (no caller-supplied price for this model), never 0.0.
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="agent",
    )
    op.create_index(
        "ix_agent_llm_usage_engagement_id", "llm_usage", ["engagement_id"], schema="agent"
    )
    op.create_index(
        "ix_agent_llm_usage_created_at", "llm_usage", ["created_at"], schema="agent"
    )
    op.create_index(
        "ix_agent_llm_usage_engagement_model",
        "llm_usage",
        ["engagement_id", "model_alias"],
        schema="agent",
    )

    # Append-only: SELECT + INSERT, no UPDATE or DELETE grant.
    op.execute(f"GRANT SELECT, INSERT ON agent.llm_usage TO {_APP_ROLE}")

    op.execute("ALTER TABLE agent.llm_usage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.llm_usage FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY llm_usage_engagement_member_only ON agent.llm_usage
        USING ({_MEMBERSHIP_CHECK})
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS llm_usage_engagement_member_only ON agent.llm_usage")
    op.drop_table("llm_usage", schema="agent")
