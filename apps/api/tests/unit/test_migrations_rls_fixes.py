"""Unit tests for the RLS-fix migrations (FIX 1 + FIX 6).

No live Postgres here — these tests render the migration SQL by capturing
what ``upgrade()``/``downgrade()`` hand to ``alembic.op.execute`` and assert
on the statements themselves. The behaviour the SQL enforces (a CM/CAE
insert actually passing the helper, a non-member seeing no retention rows)
is only provable against a live database, and no such run happened here.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load_migration(filename: str, module_name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(module_name, _MIGRATIONS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _captured_sql(module, function: str, monkeypatch) -> list[str]:  # type: ignore[no-untyped-def]
    """Runs ``module.upgrade()`` (or ``downgrade``) with ``op.execute``
    replaced by a recorder, and returns the SQL statements it was handed."""
    captured: list[str] = []

    def _record(statement: object, *args: object, **kwargs: object) -> None:
        captured.append(str(statement))

    monkeypatch.setattr(op, "execute", _record)
    getattr(module, function)()
    return captured


def test_admin_function_uses_stored_role_literals(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """FIX 1: d3a70009de09's helper compared ``role IN
    ('compliance_manager', 'cae')`` against stored values
    ``"ComplianceManager"`` / ``"CAE"`` — case-sensitive, so it always
    returned false and CM/CAE could never add or remove members. The
    replacement function must use the stored literals, and the lowercase
    forms must be gone from its body."""
    module = _load_migration("ff100001ce01_rls_admin_role_literals.py", "ff100001ce01_migration")
    statements = _captured_sql(module, "upgrade", monkeypatch)

    # Regression (9 Dec 2026, live on the Mac): the original DROP FUNCTION
    # failed with DependentObjectsStillExistError because the
    # engagement_members_admin_insert / _delete policies depend on this
    # function. The migration must use CREATE OR REPLACE — never DROP —
    # and the signature is unchanged, so the replace is total.
    assert not any("DROP FUNCTION" in s for s in statements), statements
    create = next(s for s in statements if s.strip().startswith("CREATE OR REPLACE FUNCTION"))
    assert "'ComplianceManager'" in create
    assert "'CAE'" in create
    assert "'compliance_manager'" not in create
    assert "'cae'" not in create
    assert any(
        "GRANT EXECUTE" in s and "current_user_is_engagement_admin" in s for s in statements
    ), statements


def test_admin_function_downgrade_restores_previous_definition(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A downgrade returns to the previous schema — including, honestly, the
    previous bug. Assert it recreates the d3a70009de09 definition verbatim
    rather than leaving the function dropped."""
    module = _load_migration(
        "ff100001ce01_rls_admin_role_literals.py", "ff100001ce01_migration_down"
    )
    statements = _captured_sql(module, "downgrade", monkeypatch)
    assert not any("DROP FUNCTION" in s for s in statements), statements
    create = next(s for s in statements if s.strip().startswith("CREATE OR REPLACE FUNCTION"))
    assert "'compliance_manager'" in create
    assert "'cae'" in create


def test_retention_settings_gets_engagement_member_policy(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """FIX 6: ``audit_trail.retention_settings`` (one row per engagement) had
    no RLS and relied on service-layer filtering. The migration must enable
    + force RLS and add the standard engagement-member policy, following the
    ``risk.verbalisation_settings`` pattern."""
    module = _load_migration("ff100002ce01_rls_retention_settings.py", "ff100002ce01_migration")
    statements = _captured_sql(module, "upgrade", monkeypatch)

    assert any(
        s == "ALTER TABLE audit_trail.retention_settings ENABLE ROW LEVEL SECURITY"
        for s in statements
    ), statements
    assert any(
        s == "ALTER TABLE audit_trail.retention_settings FORCE ROW LEVEL SECURITY"
        for s in statements
    ), statements
    policy = next(s for s in statements if "CREATE POLICY" in s and "retention_settings" in s)
    assert "retention_settings_engagement_member_only" in policy
    assert "identity.engagement_members" in policy
    assert "em.engagement_id = audit_trail.retention_settings.engagement_id" in policy
    assert "app.current_user_id" in policy


def test_retention_settings_downgrade_removes_policy_and_rls(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Downgrade must restore the pre-migration state (no RLS at all) —
    leaving RLS enabled with no policy would deny every row."""
    module = _load_migration(
        "ff100002ce01_rls_retention_settings.py", "ff100002ce01_migration_down"
    )
    statements = _captured_sql(module, "downgrade", monkeypatch)
    assert any(
        "DROP POLICY IF EXISTS retention_settings_engagement_member_only" in s for s in statements
    ), statements
    assert any(
        s == "ALTER TABLE audit_trail.retention_settings DISABLE ROW LEVEL SECURITY"
        for s in statements
    ), statements


def test_migration_chain_is_linear() -> None:
    """The two new migrations chain head-to-head: ff100001ce01 revises the
    previous head fe100001ce01, and ff100002ce01 revises ff100001ce01, so
    there is still exactly one Alembic head."""
    fix1 = _load_migration(
        "ff100001ce01_rls_admin_role_literals.py", "ff100001ce01_migration_chain"
    )
    fix6 = _load_migration("ff100002ce01_rls_retention_settings.py", "ff100002ce01_migration_chain")
    assert fix1.down_revision == "fe100001ce01"
    assert fix6.down_revision == fix1.revision


def test_rls_helpers_tolerate_unset_or_empty_user_setting(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Regression for the 9 Dec 2026 login 500 (trace
    04d986b7dc2850e012dfc5c6042280b9): with no RLS context bound, the
    engagement_members policies evaluated
    current_setting('app.current_user_id', true)::uuid on an empty string
    and raised InvalidTextRepresentationError. The recreated helpers and
    the self-only policy must use NULLIF(..., '')::uuid so an unbound read
    degrades to NULL (deny) instead of a 500, and must contain no bare
    cast of the setting."""
    module = _load_migration("ff100003ce01_rls_empty_user_setting.py", "ff100003ce01_migration")
    statements = _captured_sql(module, "upgrade", monkeypatch)
    sql = "\n".join(statements)
    assert "NULLIF(current_setting('app.current_user_id', true), '')::uuid" in sql
    assert "current_setting('app.current_user_id', true)::uuid" not in sql
    # Both helpers are recreated (CREATE OR REPLACE, never DROP — the admin
    # policies depend on the admin helper) and the self-only policy is
    # rewritten.
    assert any(
        s.strip().startswith("CREATE OR REPLACE FUNCTION identity.current_user_engagement_ids()")
        for s in statements
    ), statements
    assert any(
        s.strip().startswith("CREATE OR REPLACE FUNCTION identity.current_user_is_engagement_admin")
        for s in statements
    ), statements
    assert not any("DROP FUNCTION" in s for s in statements), statements
    assert any(
        "DROP POLICY IF EXISTS engagement_members_self_only" in s for s in statements
    ), statements
    assert any("CREATE POLICY engagement_members_self_only" in s for s in statements), statements
    # The admin helper keeps the stored role literals.
    admin = next(
        s
        for s in statements
        if "current_user_is_engagement_admin" in s and "CREATE OR REPLACE" in s
    )
    assert "'ComplianceManager'" in admin and "'CAE'" in admin


def test_rls_empty_setting_migration_chains_on_ff100002ce01() -> None:
    """ff100003ce01 must revise ff100002ce01 so there is still exactly one
    Alembic head."""
    fix = _load_migration("ff100003ce01_rls_empty_user_setting.py", "ff100003ce01_migration_chain")
    assert fix.down_revision == "ff100002ce01"
    assert fix.revision == "ff100003ce01"
