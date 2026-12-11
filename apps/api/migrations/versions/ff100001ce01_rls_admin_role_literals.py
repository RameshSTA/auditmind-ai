"""Fix the engagement-admin RLS helper's role literals (FIX 1).

``d3a70009de09`` created ``identity.current_user_is_engagement_admin`` with
``role IN ('compliance_manager', 'cae')`` — but the stored role values are
the ``EngagementRole`` values ``"ComplianceManager"`` / ``"CAE"``
(``identity/domain/entities.py``; stored verbatim at
``identity/infrastructure/repository.py``'s ``add_member``). PostgreSQL
string comparison is case-sensitive, so the helper always returned false
and no Compliance Manager or CAE could ever add or remove another member
(the ``engagement_members_admin_insert`` / ``engagement_members_admin_delete``
policies both gate on it).

This migration recreates the function with the correct literals.
The policies themselves are unchanged — they call the function, so they
pick the fix up with no further change. ``CREATE OR REPLACE`` is required
here: the ``engagement_members_admin_insert`` /
``engagement_members_admin_delete`` policies depend on this function, so a
plain ``DROP FUNCTION`` fails on live Postgres with
``DependentObjectsStillExistError`` (seen on the Mac, 9 Dec 2026). The
signature is unchanged (uuid -> boolean), so replacing the body is total —
no stale default or volatility can survive a replace of the same signature.

Revision ID: ff100001ce01
Revises: fe100001ce01
Create Date: 2026-12-09 19:45:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ff100001ce01"
down_revision: str | None = "fe100001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The stored role values — ``EngagementRole.COMPLIANCE_MANAGER.value`` /
# ``EngagementRole.CAE.value`` — not the lowercase spellings d3a70009de09 used.
_ADMIN_ROLES_SQL = "('ComplianceManager', 'CAE')"


def upgrade() -> None:
    # CREATE OR REPLACE, not DROP + CREATE: the admin insert/delete
    # policies depend on this function, so DROP fails live
    # (DependentObjectsStillExistError). Same signature, so the replace
    # is total for the body.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION identity.current_user_is_engagement_admin(p_engagement_id uuid)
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
                  AND role IN {_ADMIN_ROLES_SQL}
            )
        $$
        """
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION "
        "identity.current_user_is_engagement_admin(uuid) TO auditmind_app"
    )


def downgrade() -> None:
    # Restores the d3a70009de09 definition verbatim (including its bug) —
    # a downgrade returns to the previous schema, it does not fix it.
    # Same CREATE OR REPLACE form: DROP would fail against the policies.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION identity.current_user_is_engagement_admin(p_engagement_id uuid)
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
