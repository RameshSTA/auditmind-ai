"""Query executor — runs one code-defined template's SQL, and nothing else.

The safety model, in order:
1. The SQL comes from ``domain/templates.py`` — code, never the browser.
2. The executor refuses any SQL that is not a single ``SELECT`` (no semicolons,
   no second statement, no ``INSERT``/``UPDATE``/``DELETE``/``DROP``).
3. Parameters are bound (``:name``), never interpolated into the SQL string.
4. Every template's ``WHERE`` includes the engagement id, and the rows are capped.

Deliberately *not* a database-level read-only transaction: the request session
already began its transaction when the RLS user context was set (``set_config``
is the first statement), and ``SET LOCAL TRANSACTION READ ONLY`` is only legal
as a transaction's first statement — so a DB-level read-only flag cannot be
added here without restructuring the shared session lifecycle. The static
checks above are the enforcement; a future template is still code-reviewed SQL,
never user input.
"""

from __future__ import annotations

import time
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.query.domain.entities import QueryResult
from auditmind_api.shared.errors import ValidationError


def _jsonable(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


class PostgresQueryExecutor:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def execute(
        self,
        *,
        engagement_id: str,
        template_key: str,
        sql: str,
        params: dict[str, object],
        limit: int,
    ) -> QueryResult:
        normalized = sql.strip()
        if not normalized[:6].upper() == "SELECT":
            raise ValidationError(f"Template {template_key!r} is not a SELECT and cannot run.")
        if ";" in normalized:
            raise ValidationError(f"Template {template_key!r} contains more than one statement.")
        started = time.monotonic()
        bound = {"engagement_id": engagement_id, **params}
        result = await self._session.execute(text(sql), bound)
        columns = list(result.keys())
        rows = [
            {name: _jsonable(value) for name, value in zip(columns, row, strict=True)}
            for row in result.fetchmany(limit)
        ]
        return QueryResult(
            template_key=template_key,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
