"""Loads the stored Spark SQL files.

The SQL lives in real ``.sql`` files next to this package (not string
constants in Python) so the API can return the exact text that ran and the UI
can display it. Loading goes through ``importlib.resources`` so it works from
an installed wheel as well as from the source tree; a direct ``__file__``
fallback covers the source layout. ``package-data`` in ``pyproject.toml``
ships the ``*.sql`` files.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

from auditmind_api.shared.errors import NotFoundError

_SQL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")

_KNOWN_KEYS: tuple[str, ...] = (
    "silver_documents",
    "silver_chunks",
    "gold_findings_by_severity",
    "gold_risk_by_vendor",
)


def _read_sql_file(sql_key: str) -> str:
    try:
        return (resources.files(__package__) / f"{sql_key}.sql").read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError):
        path = Path(__file__).with_name(f"{sql_key}.sql")
        return path.read_text(encoding="utf-8")


class SqlFileStore:
    """``SparkSqlStore`` backed by the ``etl/sql/*.sql`` files."""

    def sql_keys(self) -> list[str]:
        return list(_KNOWN_KEYS)

    def load_sql(self, sql_key: str) -> str:
        if not _SQL_KEY_RE.match(sql_key) or sql_key not in _KNOWN_KEYS:
            raise NotFoundError(f"No stored Spark SQL for key {sql_key!r}.")
        return _read_sql_file(sql_key).strip() + "\n"
