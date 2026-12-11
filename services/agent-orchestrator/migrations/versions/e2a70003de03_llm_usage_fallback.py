"""Wave 1 — cost/latency tracking: record fallback use on every usage row.

* ``agent.llm_usage.fallback_used`` — whether the Router's fallback chain served this call
  (the serving alias differs from the requested one). ``fallback_model`` is the alias that
  actually answered. Both are measurements from the gateway adapter's response, never
  inferred afterwards — a fallback is visible in the ledger, provenance and UI, never
  silently hidden.

Revision ID: e2a70003de03
Revises: e2a70002de02
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2a70003de03"
down_revision: str | None = "e2a70002de02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_usage",
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema="agent",
    )
    op.add_column(
        "llm_usage",
        sa.Column("fallback_model", sa.String(64), nullable=True),
        schema="agent",
    )


def downgrade() -> None:
    op.drop_column("llm_usage", "fallback_model", schema="agent")
    op.drop_column("llm_usage", "fallback_used", schema="agent")
