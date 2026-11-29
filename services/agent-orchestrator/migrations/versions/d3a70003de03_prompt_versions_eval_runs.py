"""agent schema: prompt_versions + eval_runs

Two tables for the AI Engineering work in services/agent-orchestrator:

  * ``agent.prompt_versions`` — one versioned system prompt per agent role (id, role, version,
    content, model_alias, status draft/active/archived, created_by, created_at, promoted_at).
    The graph nodes resolve their system prompt from the active version for their role, falling
    back to the hardcoded prompt when none is stored.
  * ``agent.eval_runs`` — one persisted retrieval-eval run per engagement (id, engagement_id,
    status, case_count, pass_count, aggregate JSONB, created_by, created_at). The aggregate
    carries mean citation coverage, the unknown-citation count, ``judge_available``, and the
    per-case results.

Tenancy — the two tables deliberately differ, and the difference is the point:

  * ``agent.eval_runs`` follows the exact engagement-membership pattern every other
    engagement-scoped ``agent.*`` table uses (``e1f2a3b4c5d6``): ``engagement_id`` is
    denormalized onto the row and the RLS policy is the same ``identity.engagement_members``
    subquery. A user sees an eval run iff they are presently a member of that engagement.
  * ``agent.prompt_versions`` is global-by-role and carries *no* ``engagement_id``: a role's
    active prompt is the same governance-controlled wording for every engagement, and there is
    no engagement or user a row could be scoped to — the membership-subquery pattern cannot
    apply to it. Its RLS policy is therefore ``USING (true)`` (RLS still enabled + forced, so
    the "every agent table has RLS" invariant holds and the choice is explicit in SQL rather
    than an absent policy), and access is gated at the API layer instead: prompt-version
    writes require the Auditor or ComplianceManager JWT role
    (``interface/dependencies.py::require_prompt_manager``), reads require any authenticated
    user. No DELETE grant anywhere: versions are archived, never deleted.

The one-active-version-per-role invariant is enforced twice: a partial unique index on
``(role) WHERE status = 'active'`` here, and ``PromptService.promote`` archiving the
previously active version before activating the new one.

Grants: prompt_versions gets SELECT/INSERT/UPDATE (promote updates status); eval_runs gets
SELECT/INSERT only — a run is created complete and never updated afterwards, the same
append-only discipline as agent.checkpoints.

Revision ID: d3a70003de03
Revises: 79e195013d60
Create Date: 2026-11-29 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70003de03"
down_revision: str | None = "79e195013d60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

# The same membership subquery every engagement-scoped agent.* table's policy uses
# (e1f2a3b4c5d6), applied to agent.eval_runs' own denormalized engagement_id.
_EVAL_RUNS_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = eval_runs.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "prompt_versions",
        _uuid_pk(),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "model_alias", sa.String(), nullable=False, server_default="primary-model"
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _created_at(),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        schema="agent",
    )
    op.create_index(
        "ix_agent_prompt_versions_role", "prompt_versions", ["role"], schema="agent"
    )
    # Partial unique index: at most one active version per role. Drafts and archived versions
    # are unconstrained — only the active row per role is unique.
    op.execute(
        "CREATE UNIQUE INDEX uq_agent_prompt_versions_one_active_per_role "
        "ON agent.prompt_versions (role) WHERE status = 'active'"
    )

    op.create_table(
        "eval_runs",
        _uuid_pk(),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="completed"),
        sa.Column("case_count", sa.Integer(), nullable=False),
        sa.Column("pass_count", sa.Integer(), nullable=False),
        sa.Column("aggregate", JSONB(), nullable=False),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _created_at(),
        schema="agent",
    )
    op.create_index(
        "ix_agent_eval_runs_engagement_id", "eval_runs", ["engagement_id"], schema="agent"
    )

    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent.prompt_versions TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON agent.eval_runs TO {_APP_ROLE}")

    # prompt_versions: RLS enabled + forced with a permissive policy — global governance config
    # with no engagement/user owner, gated at the API layer by JWT role (see module docstring).
    op.execute("ALTER TABLE agent.prompt_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.prompt_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY prompt_versions_global_governance_only ON agent.prompt_versions
        USING (true)
        """
    )

    op.execute("ALTER TABLE agent.eval_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.eval_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY eval_runs_engagement_member_only ON agent.eval_runs
        USING ({_EVAL_RUNS_MEMBERSHIP_CHECK})
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS prompt_versions_global_governance_only ON agent.prompt_versions"
    )
    op.execute(
        "DROP POLICY IF EXISTS eval_runs_engagement_member_only ON agent.eval_runs"
    )
    op.drop_table("eval_runs", schema="agent")
    op.drop_table("prompt_versions", schema="agent")
