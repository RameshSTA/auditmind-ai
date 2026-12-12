"""Wave 1 — cost attribution on findings: which model drafted the finding, at what cost.

* ``reporting.findings.ai_model_alias`` — the registry alias that actually produced the
  draft (the serving alias, so a fallback is visible: asked ``audit-primary``, served
  ``audit-cheap`` shows as ``audit-cheap``).
* ``reporting.findings.ai_cost_usd`` — the priced cost of the single drafting model call
  (the last model call before submission), priced from the gateway config's INDEX prices;
  NULL when the model was unpriced (unknown, never 0.0).
* ``reporting.findings.ai_fallback_used`` — whether the Router's fallback chain served
  that call. All three are NULL/False for manually-authored findings (a human wrote them,
  no model call exists to attribute).

Revision ID: f2a70001ce01
Revises: f1a70001ce01
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a70001ce01"
down_revision: str | None = "f1a70001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "findings",
        sa.Column("ai_model_alias", sa.String(64), nullable=True),
        schema="reporting",
    )
    op.add_column(
        "findings",
        sa.Column("ai_cost_usd", sa.Float(), nullable=True),
        schema="reporting",
    )
    op.add_column(
        "findings",
        sa.Column("ai_fallback_used", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema="reporting",
    )


def downgrade() -> None:
    op.drop_column("findings", "ai_fallback_used", schema="reporting")
    op.drop_column("findings", "ai_cost_usd", schema="reporting")
    op.drop_column("findings", "ai_model_alias", schema="reporting")
