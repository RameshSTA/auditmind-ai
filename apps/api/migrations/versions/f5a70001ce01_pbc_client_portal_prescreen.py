"""Wave 3 — PBC client portal with AI prescreen.

* ``pbc.requests`` — structured evidence requests per engagement: title,
  expected document type, assignee (name + email), due date, status
  (requested / received / overdue / waived), priority.
* ``pbc.uploads`` — one row per uploaded file version: v2 replaces v1 as
  current, the old row (and its prescreen) stays retrievable; ``document_id``
  links an accepted upload to its ingested RAG document, ``storage_uri``
  stages the file bytes until acceptance.
* ``pbc.prescreens`` — the AI prescreen of one upload: verdict, confidence,
  model alias, whether an LLM ran, extracted fields with source snippets,
  gaps, and the human review state (pending_review / accepted / rejected).
* ``pbc.comments`` — per-request comment threads (auditor + client).
* ``pbc.reminders`` — scheduled due-date nudges (the DB is the queue).
* ``pbc.magic_links`` — magic-link grants for one-off clients: only the
  SHA-256 hash of the token is stored, never the plaintext.
* ``pbc.templates`` — roll-forward templates: a period's request list saved
  so the next period starts as a draft.

Every table carries engagement-member RLS (``FORCE``), the same subquery
pattern as the earlier contexts. The request-scoped tables (requests,
uploads, prescreens, comments) carry a second, permissive policy for
magic-link clients: a row is visible when a live, unrevoked magic link for
that engagement's assignee matches ``app.pbc_token_hash`` — the session
setting the portal dependency binds. A client therefore sees only their own
items at the database layer as well as in the service. ``magic_links``
itself is readable by members, or by the token hash itself (that is how a
portal request resolves its own link).

Every ``op.execute`` below is a single SQL statement.

Revision ID: f5a70001ce01
Revises: f4a70001ce01
Create Date: 2026-12-03 11:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "f5a70001ce01"
down_revision: str | None = "f4a70001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def _membership_check(table: str) -> str:
    return (
        "EXISTS (\n"
        "        SELECT 1 FROM identity.engagement_members em\n"
        f"        WHERE em.engagement_id = {table}.engagement_id\n"
        "          AND em.user_id = current_setting('app.current_user_id', true)::uuid\n"
        "    )"
    )


def _magic_link_check(table: str, *, assignee_expr: str) -> str:
    return (
        "EXISTS (\n"
        "        SELECT 1 FROM pbc.magic_links ml\n"
        f"        WHERE ml.engagement_id = {table}.engagement_id\n"
        "          AND ml.token_hash = current_setting('app.pbc_token_hash', true)\n"
        "          AND ml.expires_at > now()\n"
        "          AND NOT ml.revoked\n"
        f"          AND ml.assignee_email = {assignee_expr}\n"
        "    )"
    )


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _engagement_fk() -> sa.Column:
    return sa.Column(
        "engagement_id",
        UUID(as_uuid=True),
        sa.ForeignKey("identity.engagements.id"),
        nullable=False,
    )


def _ts(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if not nullable else None,
        nullable=nullable,
    )


def _grant(table: str, privileges: str) -> None:
    op.execute(f"GRANT {privileges} ON pbc.{table} TO {_APP_ROLE}")


def _rls_member_only(table: str) -> None:
    op.execute(f"ALTER TABLE pbc.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE pbc.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY "
        f"{table}_engagement_member_only ON pbc.{table} "
        f"USING ({_membership_check(table)})"
    )


def _rls_member_or_magic_link(table: str, *, assignee_expr: str) -> None:
    op.execute(f"ALTER TABLE pbc.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE pbc.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY "
        f"{table}_engagement_member_only ON pbc.{table} "
        f"USING ({_membership_check(table)})"
    )
    op.execute(
        "CREATE POLICY "
        f"{table}_magic_link_assignee_only ON pbc.{table} "
        f"USING ({_magic_link_check(table, assignee_expr=assignee_expr)})"
    )


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS pbc")
    op.execute("GRANT USAGE ON SCHEMA pbc TO auditmind_app")

    op.create_table(
        "magic_links",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("assignee_email", sa.String(255), nullable=False),
        sa.Column("assignee_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        _ts("created_at"),
        schema="pbc",
    )
    op.create_index(
        "ix_magic_links_assignee_email", "magic_links", ["assignee_email"], schema="pbc"
    )
    _grant("magic_links", "SELECT, INSERT, UPDATE")
    op.execute("ALTER TABLE pbc.magic_links ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pbc.magic_links FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY magic_links_engagement_member_only ON pbc.magic_links "
        f"USING ({_membership_check('magic_links')})"
    )
    op.execute(
        "CREATE POLICY magic_links_own_token_only ON pbc.magic_links "
        "USING ("
        "token_hash = current_setting('app.pbc_token_hash', true)"
        ")"
    )

    op.create_table(
        "requests",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("period_label", sa.String(64), nullable=False, server_default="current"),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "document_type_expected", sa.String(64), nullable=False, server_default="document"
        ),
        sa.Column("assignee_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("assignee_email", sa.String(255), nullable=False, server_default=""),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="requested"),
        sa.Column("priority", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column("waived_reason", sa.Text(), nullable=True),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        schema="pbc",
    )
    op.create_index("ix_requests_engagement_id", "requests", ["engagement_id"], schema="pbc")
    op.create_index("ix_requests_assignee_email", "requests", ["assignee_email"], schema="pbc")
    _grant("requests", "SELECT, INSERT, UPDATE")
    _rls_member_or_magic_link("requests", assignee_expr="requests.assignee_email")

    op.create_table(
        "uploads",
        _uuid_pk(),
        sa.Column(
            "request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("pbc.requests.id"),
            nullable=False,
        ),
        _engagement_fk(),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("sha256_hash", sa.String(64), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("uploaded_by", UUID(as_uuid=True), nullable=True),
        sa.Column("uploaded_via", sa.String(32), nullable=False, server_default="portal"),
        sa.Column("document_id", UUID(as_uuid=True), nullable=True),
        sa.Column("storage_uri", sa.String(512), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default="true"),
        _ts("created_at"),
        sa.UniqueConstraint(
            "request_id", "version_number", name="uq_uploads_request_version"
        ),
        schema="pbc",
    )
    op.create_index("ix_uploads_request_id", "uploads", ["request_id"], schema="pbc")
    _grant("uploads", "SELECT, INSERT, UPDATE")
    op.execute("ALTER TABLE pbc.uploads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pbc.uploads FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY uploads_engagement_member_only ON pbc.uploads "
        f"USING ({_membership_check('uploads')})"
    )
    op.execute(
        "CREATE POLICY uploads_magic_link_assignee_only ON pbc.uploads "
        "USING ("
        "EXISTS ("
        "SELECT 1 FROM pbc.requests r "
        "JOIN pbc.magic_links ml ON ml.engagement_id = r.engagement_id "
        "WHERE r.id = uploads.request_id "
        "AND ml.token_hash = current_setting('app.pbc_token_hash', true) "
        "AND ml.expires_at > now() "
        "AND NOT ml.revoked "
        "AND ml.assignee_email = r.assignee_email"
        ")"
        ")"
    )

    op.create_table(
        "prescreens",
        _uuid_pk(),
        sa.Column(
            "upload_id",
            UUID(as_uuid=True),
            sa.ForeignKey("pbc.uploads.id"),
            nullable=False,
        ),
        sa.Column(
            "request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("pbc.requests.id"),
            nullable=False,
        ),
        _engagement_fk(),
        sa.Column("verdict", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("model_alias", sa.String(64), nullable=False, server_default="audit-cheap"),
        sa.Column("llm_used", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("extracted_fields", JSONB, nullable=False, server_default="[]"),
        sa.Column("gaps", JSONB, nullable=False, server_default="[]"),
        sa.Column("reasoning", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_review"),
        sa.Column("reviewed_by", UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        schema="pbc",
    )
    op.create_index("ix_prescreens_upload_id", "prescreens", ["upload_id"], schema="pbc")
    op.create_index("ix_prescreens_request_id", "prescreens", ["request_id"], schema="pbc")
    _grant("prescreens", "SELECT, INSERT, UPDATE")
    op.execute("ALTER TABLE pbc.prescreens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pbc.prescreens FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY prescreens_engagement_member_only ON pbc.prescreens "
        f"USING ({_membership_check('prescreens')})"
    )
    op.execute(
        "CREATE POLICY prescreens_magic_link_assignee_only ON pbc.prescreens "
        "USING ("
        "EXISTS ("
        "SELECT 1 FROM pbc.requests r "
        "JOIN pbc.magic_links ml ON ml.engagement_id = r.engagement_id "
        "WHERE r.id = prescreens.request_id "
        "AND ml.token_hash = current_setting('app.pbc_token_hash', true) "
        "AND ml.expires_at > now() "
        "AND NOT ml.revoked "
        "AND ml.assignee_email = r.assignee_email"
        ")"
        ")"
    )

    op.create_table(
        "comments",
        _uuid_pk(),
        sa.Column(
            "request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("pbc.requests.id"),
            nullable=False,
        ),
        _engagement_fk(),
        sa.Column("author_kind", sa.String(16), nullable=False),
        sa.Column("author_label", sa.String(200), nullable=False, server_default=""),
        sa.Column("author_id", UUID(as_uuid=True), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        _ts("created_at"),
        schema="pbc",
    )
    op.create_index("ix_comments_request_id", "comments", ["request_id"], schema="pbc")
    _grant("comments", "SELECT, INSERT")
    op.execute("ALTER TABLE pbc.comments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pbc.comments FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY comments_engagement_member_only ON pbc.comments "
        f"USING ({_membership_check('comments')})"
    )
    op.execute(
        "CREATE POLICY comments_magic_link_assignee_only ON pbc.comments "
        "USING ("
        "EXISTS ("
        "SELECT 1 FROM pbc.requests r "
        "JOIN pbc.magic_links ml ON ml.engagement_id = r.engagement_id "
        "WHERE r.id = comments.request_id "
        "AND ml.token_hash = current_setting('app.pbc_token_hash', true) "
        "AND ml.expires_at > now() "
        "AND NOT ml.revoked "
        "AND ml.assignee_email = r.assignee_email"
        ")"
        ")"
    )

    op.create_table(
        "reminders",
        _uuid_pk(),
        sa.Column(
            "request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("pbc.requests.id"),
            nullable=False,
        ),
        _engagement_fk(),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="scheduled"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        schema="pbc",
    )
    op.create_index("ix_reminders_engagement_id", "reminders", ["engagement_id"], schema="pbc")
    _grant("reminders", "SELECT, INSERT, UPDATE")
    _rls_member_only("reminders")


    op.create_table(
        "templates",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("period_label", sa.String(64), nullable=False),
        sa.Column("items", JSONB, nullable=False, server_default="[]"),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        _ts("created_at"),
        schema="pbc",
    )
    op.create_index("ix_templates_engagement_id", "templates", ["engagement_id"], schema="pbc")
    _grant("templates", "SELECT, INSERT")
    _rls_member_only("templates")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS templates_engagement_member_only ON pbc.templates")
    op.drop_table("templates", schema="pbc")
    op.execute("DROP POLICY IF EXISTS magic_links_own_token_only ON pbc.magic_links")
    op.execute(
        "DROP POLICY IF EXISTS magic_links_engagement_member_only ON pbc.magic_links"
    )
    op.drop_table("magic_links", schema="pbc")
    op.execute("DROP POLICY IF EXISTS reminders_engagement_member_only ON pbc.reminders")
    op.drop_table("reminders", schema="pbc")
    op.execute(
        "DROP POLICY IF EXISTS comments_magic_link_assignee_only ON pbc.comments"
    )
    op.execute("DROP POLICY IF EXISTS comments_engagement_member_only ON pbc.comments")
    op.drop_table("comments", schema="pbc")
    op.execute(
        "DROP POLICY IF EXISTS prescreens_magic_link_assignee_only ON pbc.prescreens"
    )
    op.execute(
        "DROP POLICY IF EXISTS prescreens_engagement_member_only ON pbc.prescreens"
    )
    op.drop_table("prescreens", schema="pbc")
    op.execute("DROP POLICY IF EXISTS uploads_magic_link_assignee_only ON pbc.uploads")
    op.execute("DROP POLICY IF EXISTS uploads_engagement_member_only ON pbc.uploads")
    op.drop_table("uploads", schema="pbc")
    op.execute(
        "DROP POLICY IF EXISTS requests_magic_link_assignee_only ON pbc.requests"
    )
    op.execute("DROP POLICY IF EXISTS requests_engagement_member_only ON pbc.requests")
    op.drop_table("requests", schema="pbc")
