"""The app role is append-only on ``audit_trail.events`` (SELECT, INSERT). A ``FOR UPDATE`` read
needs UPDATE privilege, so any writer using one fails with "permission denied for table events"
on every audited action (uploads, sign-offs). Writers must serialise with the advisory lock."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "auditmind_api"
WRITERS = [
    SRC / "shared" / "audit_recorder.py",
    SRC / "audit_trail" / "infrastructure" / "repository.py",
]


def _code_without_comments(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_audit_writers_do_not_row_lock_the_append_only_table() -> None:
    for path in WRITERS:
        code = _code_without_comments(path)
        assert "with_for_update(" not in code, path
        assert 'LIMIT 1 FOR UPDATE"' not in code, path


def test_audit_writers_take_the_advisory_lock() -> None:
    for path in WRITERS:
        assert "lock_audit_chain(" in path.read_text(), path
