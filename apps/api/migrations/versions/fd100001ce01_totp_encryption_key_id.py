"""Wave D: TOTP Fernet-key rotation — ``encryption_key_id`` on ``totp_credentials``.

Revision ID: fd100001ce01
Revises: fc100002ce01
Create Date: 2026-12-03 12:00:00.000000

A nullable column: rows written before Wave D carry a bare Fernet token with no key id, and
they keep working — the cipher tries the whole ring newest → oldest, and the first successful
verification re-encrypts them in the versioned form. New enrolments stamp the current key id.

RLS note: no new policy — this table already follows the ``identity.credentials`` precedent
(migration ``f1a70001ce01``): no RLS, least-privilege grants to the app role only, enforcement
in the repository layer (every method filters by the owning ``user_id``). A column on the
existing table needs no new grant.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "fd100001ce01"
down_revision: str | None = "fc100002ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE identity.totp_credentials "
        "ADD COLUMN encryption_key_id VARCHAR(64)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE identity.totp_credentials DROP COLUMN encryption_key_id"
    )
