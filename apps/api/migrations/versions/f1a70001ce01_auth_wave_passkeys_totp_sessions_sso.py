"""Auth wave tables: passkeys, TOTP MFA, recovery codes, sessions, login events, SSO links,
auth challenges, per-engagement MFA requirements.

Revision ID: f1a70001ce01
Revises: e1a70003ce03
Create Date: 2026-12-03 09:30:00.000000

RLS note (deliberate, not an oversight): these tables are written *before* any user context
exists — a passkey login finishes unauthenticated, an MFA code is verified before the session
exists, an SSO callback links an identity before the user is known, and a failed login is
recorded with no authenticated caller to bind. A self-only RLS policy (``user_id =
current_setting('app.current_user_id')``) would reject every one of those writes, so these
tables follow the ``identity.credentials`` precedent (migration ``d4a19e6b7f31``): no RLS,
least-privilege grants to the app role only, and enforcement in the repository layer (every
method filters by the owning ``user_id`` or by the SHA-256 of a presented refresh token, and
the router supplies that id only from ``get_current_db_user`` or from a verified credential).
Existing RLS on ``engagement_members`` and friends is untouched.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "f1a70001ce01"
down_revision: str | None = "e1a70003ce03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def upgrade() -> None:
    op.create_table(
        "auth_challenges",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("challenge_b64", sa.String(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="identity",
    )
    op.create_table(
        "webauthn_credentials",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("credential_id", sa.String(), nullable=False, unique=True),
        sa.Column("public_key_cose", sa.String(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("transports", sa.String(), nullable=False, server_default=""),
        sa.Column("name", sa.String(), nullable=False, server_default="Passkey"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        schema="identity",
    )
    op.create_table(
        "totp_credentials",
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("encrypted_secret", sa.String(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        schema="identity",
    )
    op.create_table(
        "mfa_recovery_codes",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="identity",
    )
    op.create_table(
        "sessions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("family_id", UUID(as_uuid=True), nullable=False),
        sa.Column("refresh_token_hash", sa.String(), nullable=False, unique=True),
        sa.Column("device_label", sa.String(), nullable=False, server_default=""),
        sa.Column("ip_address", sa.String(), nullable=False, server_default=""),
        sa.Column("user_agent", sa.String(), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_from_id", UUID(as_uuid=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        schema="identity",
    )
    op.create_table(
        "login_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("ip_address", sa.String(), nullable=False, server_default=""),
        sa.Column("user_agent", sa.String(), nullable=False, server_default=""),
        sa.Column("device_label", sa.String(), nullable=False, server_default=""),
        sa.Column("suspicious", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("detail_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="identity",
    )
    op.create_table(
        "sso_identities",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("provider_subject", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("provider", "provider_subject", name="uq_sso_provider_subject"),
        schema="identity",
    )
    op.create_table(
        "engagement_mfa_requirements",
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("mfa_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="identity",
    )

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON identity.auth_challenges TO {_APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON identity.webauthn_credentials TO {_APP_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON identity.totp_credentials TO {_APP_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON identity.mfa_recovery_codes TO {_APP_ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON identity.sessions TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON identity.login_events TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON identity.sso_identities TO {_APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON identity.engagement_mfa_requirements TO {_APP_ROLE}"
    )

    op.execute("CREATE INDEX ix_sessions_user_id ON identity.sessions (user_id)")
    op.execute(
        "CREATE INDEX ix_login_events_user_created ON identity.login_events (user_id, created_at)"
    )
    op.execute(
        "CREATE INDEX ix_webauthn_credentials_user_id "
        "ON identity.webauthn_credentials (user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS identity.ix_webauthn_credentials_user_id")
    op.execute("DROP INDEX IF EXISTS identity.ix_login_events_user_created")
    op.execute("DROP INDEX IF EXISTS identity.ix_sessions_user_id")
    for table in (
        "engagement_mfa_requirements",
        "sso_identities",
        "login_events",
        "sessions",
        "mfa_recovery_codes",
        "totp_credentials",
        "webauthn_credentials",
        "auth_challenges",
    ):
        op.drop_table(table, schema="identity")
