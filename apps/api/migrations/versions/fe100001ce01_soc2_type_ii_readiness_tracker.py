"""Wave E — SOC 2 Type II readiness tracker: ``trust.type_ii_readiness_steps``.

One row per step of actually getting to Type II, seeded below in the order
the work happens: auditor selection, observation-window start, evidence
collection per control, control testing, exceptions / remediation, Type I
report, Type II observation period, Type II report. Every row starts
``not_started`` — nothing here claims progress that has not happened.

The table is firm-level (like ``trust.soc2_controls``): the same global
``USING (true)`` RLS policy as ``risk.model_versions`` — the app role is the
only reader and the API authorises above it. Least-privilege grants:
SELECT + UPDATE to the app role only; steps are seeded, never inserted or
deleted by the application.

Honesty is enforced in the service, not the schema, but the schema carries
the fields the enforcement needs: ``report_reference`` (the auditor's
report reference — the Type II step cannot be marked complete without one),
``started_at`` / ``completed_at`` (real dates for the window and the
observation period), and ``observation_months`` (3–12, recorded on the
window-start step and mirrored onto the Type II control clock).

Every ``op.execute`` below is a single SQL statement.

Revision ID: fe100001ce01
Revises: fd100001ce01
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "fe100001ce01"
down_revision: str | None = "fd100001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

#: The eight steps, in the order the work happens. ``description`` states
#: what "done" means for the step; the service enforces the per-step
#: evidence rules (owner + evidence link for auditor selection, a dated
#: 3–12 month window for the observation start, a report reference for
#: both reports) before any step may be marked complete.
_STEPS: tuple[tuple[str, str, str], ...] = (
    (
        "auditor-selection",
        "Select the auditor",
        "Engage a licensed audit firm to perform the SOC 2 examination. "
        "Done means a firm is engaged: record the owner running the "
        "selection and link the engagement letter.",
    ),
    (
        "observation-window-start",
        "Start the observation window",
        "Record the date the Type II observation window starts and its "
        "length (3–12 months). Starting the window sets the SOC 2 Type II "
        "control clock — the window cannot be backdated or compressed.",
    ),
    (
        "evidence-collection",
        "Collect evidence for every control",
        "Gather the evidence for every control on the SOC 2 checklist. "
        "Done means an evidence index exists and no control (other than "
        "the Type II clock itself) is still not started.",
    ),
    (
        "control-testing",
        "Test the controls (operating effectiveness)",
        "The auditor tests each control for operating effectiveness over "
        "the observation window. Done means the testing is complete and "
        "the test results are linked.",
    ),
    (
        "exceptions-remediation",
        "Log exceptions and remediate",
        "Every failed test is logged as an exception, remediated, and "
        "re-tested. Done means the exception log is linked — including "
        "when it records zero exceptions.",
    ),
    (
        "type-i-report",
        "Type I report",
        "The auditor's Type I report (design effectiveness at a point in "
        "time). Done means the report reference is recorded.",
    ),
    (
        "type-ii-observation",
        "Type II observation period",
        "The 3–12 month period of operating effectiveness. Done only once "
        "the observation window has actually ended — the calendar is the "
        "evidence, not a status flip.",
    ),
    (
        "type-ii-report",
        "Type II report",
        "The auditor's Type II report (operating effectiveness over the "
        "observation period). Done means the report reference is recorded. "
        "Only this step, with a real report reference, may mark SOC 2 "
        "Type II complete — there is no certified flag without a report.",
    ),
)


def upgrade() -> None:
    op.create_table(
        "type_ii_readiness_steps",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("step_code", sa.Text, nullable=False, unique=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="not_started"),
        sa.Column("owner", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("evidence_link", sa.Text, nullable=False, server_default=""),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("report_reference", sa.Text, nullable=True),
        sa.Column("observation_months", sa.Integer, nullable=True),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="trust",
    )
    for code, title, description in _STEPS:
        op.execute(
            sa.text(
                "INSERT INTO trust.type_ii_readiness_steps "
                "(step_code, title, description) "
                "VALUES (:code, :title, :description)"
            ).bindparams(code=code, title=title, description=description)
        )
    op.execute("ALTER TABLE trust.type_ii_readiness_steps ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trust.type_ii_readiness_steps FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY type_ii_readiness_steps_global_policy "
        "ON trust.type_ii_readiness_steps USING (true)"
    )
    op.execute(
        f"GRANT SELECT, UPDATE ON trust.type_ii_readiness_steps TO {_APP_ROLE}"
    )


def downgrade() -> None:
    op.execute("DROP TABLE trust.type_ii_readiness_steps")
