"""Unit tests for shared/leader_lock.py against a fake engine: they check the lock lifecycle (try,
yield, unlock) without a database. The real Postgres behaviour of pg_try_advisory_lock is covered
by the integration suite."""

from __future__ import annotations

from typing import Any

import pytest

from auditmind_api.shared.leader_lock import leader_lock


class FakeResult:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar(self) -> Any:
        return self._value


class FakeConn:
    def __init__(self, *, grant: bool, unlock_fails: bool = False) -> None:
        self.grant = grant
        self.unlock_fails = unlock_fails
        self.statements: list[str] = []
        self.params: list[dict[str, Any]] = []
        self.invalidated = False

    async def execute(self, statement: Any, params: dict[str, Any]) -> FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        self.params.append(params)
        if "pg_advisory_unlock" in sql:
            if self.unlock_fails:
                raise RuntimeError("connection lost")
            return FakeResult(True)
        return FakeResult(self.grant)

    async def invalidate(self) -> None:
        self.invalidated = True


class FakeEngine:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.closed = False

    def connect(self) -> FakeEngine:
        return self

    async def __aenter__(self) -> FakeConn:
        return self.conn

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True


async def test_leader_gets_true_and_releases_the_lock() -> None:
    conn = FakeConn(grant=True)
    engine = FakeEngine(conn)
    async with leader_lock(engine, "job") as is_leader:  # type: ignore[arg-type]
        assert is_leader is True
        assert len(conn.statements) == 1  # locked, not yet unlocked
    assert "pg_try_advisory_lock" in conn.statements[0]
    assert "pg_advisory_unlock" in conn.statements[1]
    assert conn.params == [{"name": "job"}, {"name": "job"}]
    assert engine.closed


async def test_non_leader_gets_false_and_never_unlocks() -> None:
    conn = FakeConn(grant=False)
    async with leader_lock(FakeEngine(conn), "job") as is_leader:  # type: ignore[arg-type]
        assert is_leader is False
    assert len(conn.statements) == 1
    assert "pg_advisory_unlock" not in conn.statements[0]


async def test_lock_is_released_when_the_body_raises() -> None:
    conn = FakeConn(grant=True)
    with pytest.raises(ValueError):
        async with leader_lock(FakeEngine(conn), "job"):  # type: ignore[arg-type]
            raise ValueError("pass failed")
    assert any("pg_advisory_unlock" in s for s in conn.statements)


async def test_failed_unlock_invalidates_the_connection() -> None:
    conn = FakeConn(grant=True, unlock_fails=True)
    async with leader_lock(FakeEngine(conn), "job") as is_leader:  # type: ignore[arg-type]
        assert is_leader is True
    assert conn.invalidated is True
