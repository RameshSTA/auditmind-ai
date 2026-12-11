"""A faithful fake Spark session for ETL runner tests.

Mirrors the real PySpark API surface the runner uses — ``SparkSession.builder.master(..)
.appName(..).getOrCreate()``, ``spark.createDataFrame(rows, schema=...)``,
``spark.sql(sql)``, ``DataFrame.count() / .limit(n) / .collect() /
.createOrReplaceTempView(name)``, ``Row.asDict()`` — and executes the SQL against an in-memory
SQLite database, exactly like the ``sqlite-compat`` engine does. That is the honest boundary:
the fake proves the runner's *Spark path* (session creation, view seeding with explicit
schemas, stage materialisation, DQ checks, fail-fast, engine labelling) against the real
stored SQL text — it does not prove Spark's own engine. The real engine is proved on the Mac
with ``scripts/prove_spark_etl.py`` (see ``docs/engineering/ETL_SPARK.md``); no Java runtime
exists in this environment, so a real Spark session cannot start here.

Two deliberate mirrors of real Spark behaviour, so the fake catches the bugs the real path
has: ``createDataFrame`` with no rows and no schema raises (Spark cannot infer a schema from
empty data — the runner now always passes an explicit schema), and any use after ``stop()``
raises.
"""

from __future__ import annotations

import sqlite3
from typing import Any

_SPARK_TO_SQLITE: dict[str, str] = {
    "STRING": "TEXT",
    "BIGINT": "INTEGER",
    "DOUBLE": "REAL",
}


def _columns_for(schema: object, rows: list[dict[str, object]]) -> list[tuple[str, str]]:
    """Resolves ``createDataFrame`` columns: an explicit schema wins; without one, the first
    row's keys are inferred (and empty data with no schema raises, like real Spark)."""
    if schema is None:
        if not rows:
            raise ValueError("can not infer schema from empty data")
        first = rows[0]
        return [(name, _sqlite_type(value)) for name, value in first.items()]
    if isinstance(schema, list):
        columns: list[tuple[str, str]] = []
        for item in schema:
            if isinstance(item, tuple):
                name, spark_type = item
                columns.append((name, _SPARK_TO_SQLITE.get(spark_type, "TEXT")))
            else:
                columns.append((str(item), "TEXT"))
        return columns
    field_names = getattr(schema, "fieldNames", None)
    if callable(field_names):
        return [(name, "TEXT") for name in field_names()]
    fields = getattr(schema, "fields", None)
    if fields is not None:
        return [(field.name, "TEXT") for field in fields]
    raise ValueError(f"Unsupported fake-Spark schema: {schema!r}.")


def _sqlite_type(value: object) -> str:
    if isinstance(value, bool):
        return "INTEGER"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "REAL"
    return "TEXT"


class FakeRow:
    """A Spark ``Row``: attribute access, ``row["col"]``, and positional ``row[0]``."""

    def __init__(self, values: dict[str, object]) -> None:
        self._values = dict(values)
        self._keys = list(values.keys())

    def asDict(self) -> dict[str, object]:
        return dict(self._values)

    def __getitem__(self, key: str | int) -> object:
        if isinstance(key, int):
            return self._values[self._keys[key]]
        return self._values[key]

    def __getattr__(self, name: str) -> object:
        try:
            return self._values[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class FakeDataFrame:
    """A Spark ``DataFrame`` backed by one SQLite connection (shared with the session).

    Two modes: a SQL query (``spark.sql``) or seed rows (``createDataFrame``). A SQL frame is
    lazy like the real thing — ``count()``/``collect()`` execute it; ``createOrReplaceTempView``
    materialises it as a table the next stage's SQL can read.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        sql: str | None = None,
        rows: list[dict[str, object]] | None = None,
        columns: list[tuple[str, str]] | None = None,
    ) -> None:
        self._conn = conn
        self._sql = sql
        self._rows = rows
        self._columns = columns

    def _execute(self, sql: str) -> list[FakeRow]:
        cursor = self._conn.execute(sql)
        names = [description[0] for description in cursor.description or []]
        return [FakeRow(dict(zip(names, row, strict=True))) for row in cursor.fetchall()]

    def count(self) -> int:
        if self._sql is not None:
            return int(self._conn.execute(f"SELECT COUNT(*) FROM ({self._sql})").fetchone()[0])
        return len(self._rows or [])

    def limit(self, n: int) -> FakeDataFrame:
        if self._sql is not None:
            return FakeDataFrame(self._conn, sql=f"SELECT * FROM ({self._sql}) LIMIT {n}")
        return FakeDataFrame(self._conn, rows=(self._rows or [])[:n], columns=self._columns)

    def collect(self) -> list[FakeRow]:
        if self._sql is not None:
            return self._execute(self._sql)
        return [FakeRow(dict(row)) for row in (self._rows or [])]

    def createOrReplaceTempView(self, name: str) -> None:
        quoted = f'"{name}"'
        self._conn.execute(f"DROP TABLE IF EXISTS {quoted}")
        if self._sql is not None:
            self._conn.execute(f"CREATE TABLE {quoted} AS {self._sql}")
        else:
            columns = self._columns or []
            ddl = ", ".join(f'"{col}" {ctype}' for col, ctype in columns)
            self._conn.execute(f"CREATE TABLE {quoted} ({ddl})")
            if self._rows:
                names = [col for col, _ in columns]
                placeholders = ", ".join("?" for _ in names)
                col_list = ", ".join(f'"{col}"' for col in names)
                self._conn.executemany(
                    f"INSERT INTO {quoted} ({col_list}) VALUES ({placeholders})",
                    [[row.get(col) for col in names] for row in self._rows],
                )
        self._conn.commit()


class _FakeBuilder:
    """Mirrors ``SparkSession.builder``: ``.master(..).appName(..).getOrCreate()``."""

    def __init__(self) -> None:
        self._master: str | None = None
        self._app_name: str | None = None

    def master(self, master: str) -> _FakeBuilder:
        self._master = master
        return self

    def appName(self, name: str) -> _FakeBuilder:
        self._app_name = name
        return self

    def getOrCreate(self) -> FakeSparkSession:
        return FakeSparkSession(master=self._master, app_name=self._app_name)


class FakeSparkSession:
    """A Spark session whose SQL executes against an in-memory SQLite database."""

    builder = _FakeBuilder()

    def __init__(self, *, master: str | None = None, app_name: str | None = None) -> None:
        self.master = master
        self.app_name = app_name
        self.stopped = False
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row

    def _check_open(self) -> None:
        if self.stopped:
            raise RuntimeError("Spark session has been stopped.")

    def sql(self, sql_text: str) -> FakeDataFrame:
        self._check_open()
        return FakeDataFrame(self._conn, sql=sql_text)

    def createDataFrame(self, data: list[dict[str, object]], schema: Any = None) -> FakeDataFrame:
        self._check_open()
        rows = list(data)
        columns = _columns_for(schema, rows)
        return FakeDataFrame(self._conn, rows=rows, columns=columns)

    def stop(self) -> None:
        self.stopped = True
        self._conn.close()


def fake_spark_session_factory(app_name: str) -> FakeSparkSession:
    """Builds a fake session the way the runner builds a real one (builder → master →
    appName → getOrCreate). Passed as ``spark_session_factory`` to ``execute_pipeline``."""
    return FakeSparkSession.builder.master("local[*]").appName(app_name).getOrCreate()
