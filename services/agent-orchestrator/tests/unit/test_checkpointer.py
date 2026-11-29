"""Unit tests for the durable checkpointer wiring (``infrastructure/checkpointer.py``).

No database is involved: the Postgres path is exercised through the module's own
``_open_postgres_saver`` seam (monkeypatched with a fake saver), and the failure path
through a raising opener. What is asserted here is the *wiring contract* — the DSN
shape (psycopg scheme, encoded password, checkpoint-schema search_path), the
Postgres-or-loud-fallback choice, and the process-wide singleton behaviour. The proof
that a real ``AsyncPostgresSaver`` actually survives a restart is the integration test
(``tests/integration/test_checkpointer_postgres.py``), which needs a live Postgres.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import agent_orchestrator.infrastructure.checkpointer as checkpointer_module
from agent_orchestrator.infrastructure.checkpointer import (
    CHECKPOINT_SCHEMA,
    build_checkpointer_dsn,
    close_checkpointer,
    get_checkpointer,
    get_checkpointer_backend,
    init_checkpointer,
)
from agent_orchestrator.shared.settings import Settings


def _test_settings() -> Settings:
    return Settings(
        database_host="db.example.invalid",
        database_port=5433,
        database_name="auditmind",
        database_app_user="auditmind_app",
        database_app_password="p@ss:word/x",
    )


@pytest.fixture(autouse=True)
async def _reset_checkpointer() -> AsyncIterator[None]:
    yield
    await close_checkpointer()


def test_dsn_is_a_psycopg_dsn_with_the_checkpoint_schema_search_path() -> None:
    dsn = build_checkpointer_dsn(_test_settings())

    assert dsn.startswith("postgresql://auditmind_app:")
    assert "db.example.invalid:5433/auditmind" in dsn
    # Not an asyncpg/SQLAlchemy URL — AsyncPostgresSaver connects with psycopg itself.
    assert "postgresql+asyncpg" not in dsn
    assert f"search_path%3D{CHECKPOINT_SCHEMA}" in dsn


def test_dsn_percent_encodes_a_password_with_url_special_characters() -> None:
    dsn = build_checkpointer_dsn(_test_settings())

    # "p@ss:word/x" must not appear raw (it would corrupt the DSN's authority part);
    # its encoded form must.
    assert "p@ss:word/x" not in dsn
    assert "p%40ss%3Aword%2Fx" in dsn


def test_dsn_honours_an_explicit_schema() -> None:
    dsn = build_checkpointer_dsn(_test_settings(), schema="custom_schema")

    assert "search_path%3Dcustom_schema" in dsn


def test_get_checkpointer_before_init_is_one_shared_in_memory_saver() -> None:
    first = get_checkpointer()
    second = get_checkpointer()

    assert isinstance(first, InMemorySaver)
    assert first is second
    assert get_checkpointer_backend() == "memory"


class FakePostgresSaver:
    """Stands in for a real ``AsyncPostgresSaver``: ``setup()`` records that the
    checkpointer's tables were created, nothing else."""

    def __init__(self) -> None:
        self.setup_calls = 0

    async def setup(self) -> None:
        self.setup_calls += 1


async def test_init_uses_postgres_when_the_saver_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[FakePostgresSaver] = []

    @asynccontextmanager
    async def _fake_opener(dsn: str) -> AsyncIterator[FakePostgresSaver]:
        saver = FakePostgresSaver()
        opened.append(saver)
        yield saver

    monkeypatch.setattr(checkpointer_module, "_open_postgres_saver", _fake_opener)

    saver = await init_checkpointer(_test_settings())

    assert saver is opened[0]
    assert opened[0].setup_calls == 1
    assert get_checkpointer_backend() == "postgres"
    assert get_checkpointer() is saver


async def test_init_is_idempotent_and_opens_the_saver_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opens = 0

    @asynccontextmanager
    async def _fake_opener(dsn: str) -> AsyncIterator[FakePostgresSaver]:
        nonlocal opens
        opens += 1
        yield FakePostgresSaver()

    monkeypatch.setattr(checkpointer_module, "_open_postgres_saver", _fake_opener)

    first = await init_checkpointer(_test_settings())
    second = await init_checkpointer(_test_settings())

    assert first is second
    assert opens == 1


async def test_init_falls_back_to_memory_when_postgres_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _failing_opener(dsn: str) -> AsyncIterator[Any]:
        raise RuntimeError("connection refused")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(checkpointer_module, "_open_postgres_saver", _failing_opener)

    saver = await init_checkpointer(_test_settings())

    assert isinstance(saver, InMemorySaver)
    assert get_checkpointer_backend() == "memory"
    assert get_checkpointer() is saver


async def test_init_falls_back_to_memory_when_psycopg_cannot_be_imported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exact failure a bare venv (no system libpq, no psycopg[binary]) hits: the
    lazy ``psycopg`` import inside the opener raises ImportError, and the service must
    still boot on the fallback rather than crash at startup."""

    @asynccontextmanager
    async def _failing_opener(dsn: str) -> AsyncIterator[Any]:
        raise ImportError("No module named 'psycopg'")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(checkpointer_module, "_open_postgres_saver", _failing_opener)

    saver = await init_checkpointer(_test_settings())

    assert isinstance(saver, InMemorySaver)
    assert get_checkpointer_backend() == "memory"


async def test_close_resets_to_the_shared_in_memory_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _fake_opener(dsn: str) -> AsyncIterator[FakePostgresSaver]:
        yield FakePostgresSaver()

    monkeypatch.setattr(checkpointer_module, "_open_postgres_saver", _fake_opener)
    await init_checkpointer(_test_settings())
    assert get_checkpointer_backend() == "postgres"

    await close_checkpointer()

    assert get_checkpointer_backend() == "memory"
    assert isinstance(get_checkpointer(), InMemorySaver)
    # And it can initialise again afterwards.
    saver = await init_checkpointer(_test_settings())
    assert get_checkpointer_backend() == "postgres"
    assert get_checkpointer() is saver
