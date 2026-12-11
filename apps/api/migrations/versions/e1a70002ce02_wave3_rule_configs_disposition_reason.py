"""Wave 3 (Phase 1) — rule-config store + anomaly disposition reasons.

* ``risk.rule_configs`` — one row per rule holding the approved threshold
  overrides (JSONB, only the overridden keys). Absence of a row means engine
  defaults. Global, like the model registry: thresholds are deployment-wide,
  not per engagement, so no RLS member policy applies — access is through the
  role-gated API only (read: any engagement member; approve: Auditor / Fraud
  Analyst via the feedback-approval endpoint).
* ``risk.anomalies.disposition_reason`` — the auditor's reason recorded at
  disposition time, feeding the feedback loop. The column-scoped UPDATE grant
  on ``risk.anomalies`` is extended to cover it (the app role could previously
  update only ``status, reviewed_by, reviewed_at``).

Revision ID: e1a70002ce02
Revises: e1a70001ce01
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "e1a70002ce02"
down_revision: str | None = "e1a70001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def upgrade() -> None:
    op.create_table(
        "rule_configs",
        sa.Column("rule", sa.String(64), primary_key=True),
        sa.Column("config", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="risk",
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON risk.rule_configs TO {_APP_ROLE}")

    op.add_column(
        "anomalies",
        sa.Column("disposition_reason", sa.Text(), nullable=True),
        schema="risk",
    )
    # The app role's column-scoped UPDATE on anomalies must cover the new
    # column, or dispositions with a reason fail at the database.
    op.execute(
        f"GRANT UPDATE (status, reviewed_by, reviewed_at, disposition_reason) "
        f"ON risk.anomalies TO {_APP_ROLE}"
    )


def downgrade() -> None:
    op.execute(
        f"REVOKE UPDATE (status, reviewed_by, reviewed_at, disposition_reason) "
        f"ON risk.anomalies FROM {_APP_ROLE}"
    )
    op.execute(f"GRANT UPDATE (status, reviewed_by, reviewed_at) ON risk.anomalies TO {_APP_ROLE}")
    op.drop_column("anomalies", "disposition_reason", schema="risk")
    op.drop_table("rule_configs", schema="risk")
