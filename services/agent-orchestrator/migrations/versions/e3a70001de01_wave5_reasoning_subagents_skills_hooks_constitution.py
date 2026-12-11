"""Wave 5 tables — transparent reasoning, specialist subagents,
versioned procedure packs (skills), deterministic hooks, and the
Audit Constitution.

Seven tables in the ``agent`` schema:

* ``agent.reasoning_traces`` — one summarised reasoning trace per
  investigation step (never raw chain-of-thought: there is no column
  that could hold it). Append-only.
* ``agent.subagent_activities`` — one specialist subagent run
  (explorer / reviewer / adjudicator) with the summary it returned.
  Append-only.
* ``agent.compaction_events`` — one summarise-and-continue event per
  long investigation. Append-only.
* ``agent.skill_packs`` — versioned procedure packs (draft → active,
  one active version per name). Global-by-name, like prompt versions.
* ``agent.skill_invocations`` — which skill version a run invoked.
  Append-only.
* ``agent.hook_events`` — every deterministic hook outcome, pass or
  block. Append-only.
* ``agent.constitution_versions`` — versions of the Audit
  Constitution (draft → active, one active version). Global, like
  prompt versions.

Tenancy: the engagement-scoped tables use the standard membership RLS
policy (same subquery every other engagement-scoped ``agent.*`` table
uses). The global tables (``skill_packs``,
``constitution_versions``) carry a deliberately permissive
``USING (true)`` policy and are gated at the API layer by JWT role
(Auditor / ComplianceManager for writes), the same as
``agent.prompt_versions``. Grants follow the same discipline as the
rest of the schema: append-only tables get SELECT + INSERT only;
versioned tables get SELECT + INSERT + UPDATE (status changes on
promote) and no DELETE.

Revision ID: e3a70001de01
Revises: e2a70004de04
Create Date: 2026-12-03 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "e3a70001de01"
down_revision: str | None = "e2a70004de04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

# The same membership subquery every engagement-scoped agent.* table's policy uses
# (e1f2a3b4c5d6), applied to each engagement-scoped Wave 5 table's own denormalized
# engagement_id.
_MEMBERSHIP_CHECK = """
EXISTS (
    SELECT 1 FROM identity.engagement_members em
    WHERE em.engagement_id = {table}.engagement_id
    AND em.user_id = current_setting('app.current_user_id', true)::uuid
)
"""


def _engagement_table(
    name: str,
    *columns: sa.Column,  # type: ignore[no-untyped-def]
) -> None:
    op.create_table(name, *columns, schema="agent")
    op.create_index(f"ix_agent_{name}_engagement_id", name, ["engagement_id"], schema="agent")
    # Append-only: SELECT + INSERT, no UPDATE or DELETE grant.
    op.execute(f"GRANT SELECT, INSERT ON agent.{name} TO {_APP_ROLE}")
    op.execute(f"ALTER TABLE agent.{name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE agent.{name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY {name}_engagement_member_only ON agent.{name}
        USING ({_MEMBERSHIP_CHECK.format(table=name)})
        """
    )


def upgrade() -> None:
    _engagement_table(
        "reasoning_traces",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("engagement_id", UUID(as_uuid=True),
                  sa.ForeignKey("identity.engagements.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("finding_id", UUID(as_uuid=True), nullable=True),
        sa.Column("step_name", sa.String(), nullable=False),
        sa.Column("effort", sa.String(), nullable=False),
        sa.Column("model_alias", sa.String(), nullable=False),
        sa.Column("considered", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("ruled_out", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("what_would_change", sa.Text(), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("thinking_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("abstained", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_agent_reasoning_traces_run_id", "reasoning_traces", ["run_id"], schema="agent"
    )
    op.create_index(
        "ix_agent_reasoning_traces_finding_id",
        "reasoning_traces",
        ["finding_id"],
        schema="agent",
    )

    _engagement_table(
        "subagent_activities",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("engagement_id", UUID(as_uuid=True),
                  sa.ForeignKey("identity.engagements.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("finding_id", UUID(as_uuid=True), nullable=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("model_alias", sa.String(), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("verdict", sa.String(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("challenge_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_agent_subagent_activities_run_id",
        "subagent_activities",
        ["run_id"],
        schema="agent",
    )

    _engagement_table(
        "compaction_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("engagement_id", UUID(as_uuid=True),
                  sa.ForeignKey("identity.engagements.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False),
        sa.Column("steps_compacted", sa.Integer(), nullable=False),
        sa.Column("tokens_before", sa.Integer(), nullable=False),
        sa.Column("tokens_after", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_agent_compaction_events_run_id", "compaction_events", ["run_id"], schema="agent"
    )

    _engagement_table(
        "skill_invocations",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("engagement_id", UUID(as_uuid=True),
                  sa.ForeignKey("identity.engagements.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False),
        sa.Column("skill_name", sa.String(), nullable=False),
        sa.Column("skill_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="invoked"),
        sa.Column("result_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_agent_skill_invocations_run_id", "skill_invocations", ["run_id"], schema="agent"
    )

    _engagement_table(
        "hook_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("engagement_id", UUID(as_uuid=True),
                  sa.ForeignKey("identity.engagements.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("hook", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # Global tables: versioned, no engagement_id, permissive RLS + API-layer role gate.
    op.create_table(
        "skill_packs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("steps", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column(
            "expected_evidence",
            JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        schema="agent",
    )
    op.create_index("ix_agent_skill_packs_name", "skill_packs", ["name"], schema="agent")
    op.execute(
        "CREATE UNIQUE INDEX uq_agent_skill_packs_one_active_per_name "
        "ON agent.skill_packs (name) WHERE status = 'active'"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent.skill_packs TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.skill_packs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.skill_packs FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY skill_packs_all ON agent.skill_packs USING (true)")

    op.create_table(
        "constitution_versions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("principles", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        schema="agent",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_agent_constitution_one_active "
        "ON agent.constitution_versions (status) WHERE status = 'active'"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent.constitution_versions TO {_APP_ROLE}")
    op.execute("ALTER TABLE agent.constitution_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.constitution_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY constitution_versions_all ON agent.constitution_versions USING (true)"
    )


def downgrade() -> None:
    for table in (
        "reasoning_traces",
        "subagent_activities",
        "compaction_events",
        "skill_invocations",
        "hook_events",
    ):
        op.execute(f"DROP POLICY IF EXISTS {table}_engagement_member_only ON agent.{table}")
        op.drop_table(table, schema="agent")
    op.execute("DROP POLICY IF EXISTS skill_packs_all ON agent.skill_packs")
    op.drop_table("skill_packs", schema="agent")
    op.execute("DROP POLICY IF EXISTS constitution_versions_all ON agent.constitution_versions")
    op.drop_table("constitution_versions", schema="agent")
