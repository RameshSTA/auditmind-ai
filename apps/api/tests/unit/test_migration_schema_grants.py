"""Regression: every schema a migration creates must also grant the app role USAGE on it.

``etl``, ``dashboards`` and ``trust`` were created with table-level grants but no schema USAGE, so
their endpoints answered HTTP 500 ("permission denied for schema ...") only on a live database.
"""

import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def test_every_created_schema_grants_usage_to_app_role() -> None:
    created: set[str] = set()
    granted: set[str] = set()
    for path in VERSIONS.glob("*.py"):
        text = path.read_text()
        created |= set(re.findall(r"CREATE SCHEMA(?: IF NOT EXISTS)? ([a-z_]+)", text))
        granted |= set(re.findall(r"GRANT USAGE ON SCHEMA ([a-z_]+)", text))
        # Loop-style grants: GRANT USAGE ON SCHEMA {schema} with a literal tuple of names.
        if "GRANT USAGE ON SCHEMA {schema}" in text:
            for names in re.findall(r"_SCHEMAS\s*=\s*\(([^)]*)\)", text):
                granted |= set(re.findall(r'"([a-z_]+)"', names))
    assert created - granted == set(), f"schemas without USAGE grant: {sorted(created - granted)}"


def test_single_alembic_head() -> None:
    revisions: dict[str, str | None] = {}
    for path in VERSIONS.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
        down = re.search(r'^down_revision[^=]*=\s*(?:None|"([^"]+)")', text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
    parents = {d for d in revisions.values() if d}
    assert len([r for r in revisions if r not in parents]) == 1
