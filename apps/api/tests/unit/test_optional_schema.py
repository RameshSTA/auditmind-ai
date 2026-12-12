"""``read_if_schema_present``: a missing optional schema reads as "no data" without aborting the
caller's transaction; every other database error still propagates."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, ProgrammingError

from auditmind_api.shared.optional_schema import read_if_schema_present


class _Savepoint:
    def __init__(self) -> None:
        self.entered = 0

    async def __aenter__(self) -> None:
        self.entered += 1

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Session:
    def __init__(self) -> None:
        self.savepoint = _Savepoint()

    def begin_nested(self) -> _Savepoint:
        return self.savepoint


def _db_error(sqlstate: str) -> DBAPIError:
    return ProgrammingError("SELECT 1", {}, SimpleNamespace(sqlstate=sqlstate))  # type: ignore[arg-type]


async def test_returns_the_read_result_inside_a_savepoint() -> None:
    session = _Session()

    async def read() -> str:
        return "rows"

    result = await read_if_schema_present(session, read, default="none")  # type: ignore[arg-type]

    assert result == "rows"
    assert session.savepoint.entered == 1


@pytest.mark.parametrize("sqlstate", ["42P01", "3F000"])
async def test_a_missing_table_or_schema_reads_as_the_default(sqlstate: str) -> None:
    async def read() -> Any:
        raise _db_error(sqlstate)

    result = await read_if_schema_present(_Session(), read, default=None)  # type: ignore[arg-type]

    assert result is None


async def test_other_database_errors_still_propagate() -> None:
    async def read() -> Any:
        raise _db_error("42703")  # undefined_column — a real bug, must not be masked

    with pytest.raises(DBAPIError):
        await read_if_schema_present(_Session(), read, default=None)  # type: ignore[arg-type]
