"""Phase 5 — governance write paths.

* ``identity.engagement_members`` admin write-path policies. This is the
  "future admin feature" the identity schema migration's docstring named and
  deliberately declined to build: membership assignment needs its own,
  separate write-path policy rather than retrofitting the self-service one.
  Two new policies, both gated on a SECURITY DEFINER helper (the same
  recursion-safe pattern the roster-visibility migration established —
  a policy subquery over ``engagement_members`` itself recurses):
  - ``engagement_members_admin_insert`` — a member with role
    ``compliance_manager`` or ``cae`` in the engagement may add other members.
  - ``engagement_members_admin_delete`` — the same admin roles may remove a
    member, and any member may remove themselves.
  The ``DELETE`` grant is new (``INSERT`` was granted by the signup
  migration); there is deliberately no UPDATE grant — a role change is a
  remove + re-add, so the record of what was granted stays auditable.
* ``reporting.reports`` gains an approval state: ``status`` (``draft`` /
  ``approved`` / ``rejected``, default ``draft``) plus ``reviewed_by`` /
  ``reviewed_at``. A generated report starts as a draft; approval is a
  separate, four-eyes human act (the author cannot approve their own report).

Revision ID: d3a70009de09
Revises: d3a70008de08
Create Date: 2026-12-02 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3a70009de09"
down_revision: str | None = "d3a70008de08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION identity.current_user_is_engagement_admin(p_engagement_id uuid)
        RETURNS boolean
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = identity, pg_temp
        AS $$
            SELECT EXISTS (
                SELECT 1 FROM identity.engagement_members
                WHERE engagement_id = p_engagement_id
                  AND user_id = current_setting('app.current_user_id', true)::uuid
                  AND role IN ('compliance_manager', 'cae')
            )
        $$
        """
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION "
        "identity.current_user_is_engagement_admin(uuid) TO auditmind_app"
    )
    op.execute("GRANT DELETE ON identity.engagement_members TO auditmind_app")
    op.execute(
        """
        CREATE POLICY engagement_members_admin_insert ON identity.engagement_members
        FOR INSERT
        WITH CHECK (identity.current_user_is_engagement_admin(engagement_id))
        """
    )
    op.execute(
        """
        CREATE POLICY engagement_members_admin_delete ON identity.engagement_members
        FOR DELETE
        USING (
            identity.current_user_is_engagement_admin(engagement_id)
            OR user_id = current_setting('app.current_user_id', true)::uuid
        )
        """
    )

    op.add_column(
        "reports",
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        schema="reporting",
    )
    op.add_column(
        "reports",
        sa.Column("reviewed_by", sa.UUID(as_uuid=True), nullable=True),
        schema="reporting",
    )
    op.add_column(
        "reports",
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        schema="reporting",
    )


def downgrade() -> None:
    op.drop_column("reports", "reviewed_at", schema="reporting")
    op.drop_column("reports", "reviewed_by", schema="reporting")
    op.drop_column("reports", "status", schema="reporting")
    op.execute(
        "DROP POLICY IF EXISTS engagement_members_admin_delete "
        "ON identity.engagement_members"
    )
    op.execute(
        "DROP POLICY IF EXISTS engagement_members_admin_insert "
        "ON identity.engagement_members"
    )
    op.execute("REVOKE DELETE ON identity.engagement_members FROM auditmind_app")
    op.execute(
        "DROP FUNCTION IF EXISTS identity.current_user_is_engagement_admin(uuid)"
    )
