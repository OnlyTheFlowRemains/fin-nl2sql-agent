"""Query execution against a read-only connection.

The guard in `guard.py` is parsing, and parsing can be wrong. This module is
the layer that holds when it is: SQLite is opened in read-only mode via URI, so
a write that slips past every regex still fails at the engine.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_SECONDS = 5.0


class QueryError(RuntimeError):
    """Execution failed. Carries the raw DB message for the repair loop."""


@dataclass
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    elapsed_ms: float
    truncated: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sql": self.sql,
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "truncated": self.truncated,
            "notes": self.notes,
        }


def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing database file read-only.

    `mode=ro` is enforced by SQLite itself — this is a real control, unlike a
    keyword denylist. Requires the file to exist; it will not create one.
    """
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


class QueryExecutor:
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_rows: int = 200,
    ) -> None:
        self.conn = conn
        self.timeout_seconds = timeout_seconds
        self.max_rows = max_rows

    def _install_interrupt(self) -> None:
        """Abort a runaway query instead of hanging the request.

        SQLite has no statement timeout, but the progress handler is called
        every N VM instructions and a non-zero return aborts. This is the
        standard way to bound query time in-process.
        """
        deadline = time.monotonic() + self.timeout_seconds

        def _handler() -> int:
            return 1 if time.monotonic() > deadline else 0

        self.conn.set_progress_handler(_handler, 10_000)

    def run(self, sql: str) -> QueryResult:
        self._install_interrupt()
        started = time.perf_counter()
        try:
            cursor = self.conn.execute(sql)
            fetched = cursor.fetchmany(self.max_rows + 1)
        except sqlite3.OperationalError as exc:
            raise QueryError(str(exc)) from exc
        except sqlite3.DatabaseError as exc:
            raise QueryError(str(exc)) from exc
        finally:
            self.conn.set_progress_handler(None, 0)

        elapsed = (time.perf_counter() - started) * 1000.0
        columns = [d[0] for d in cursor.description] if cursor.description else []
        truncated = len(fetched) > self.max_rows
        rows = [dict(row) for row in fetched[: self.max_rows]]
        notes = [f"result truncated to {self.max_rows} rows"] if truncated else []
        return QueryResult(
            sql=sql,
            columns=columns,
            rows=rows,
            elapsed_ms=elapsed,
            truncated=truncated,
            notes=notes,
        )

    def explain(self, sql: str) -> list[str]:
        """EXPLAIN QUERY PLAN — used to warn about full scans before executing."""
        try:
            rows = self.conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
        except sqlite3.DatabaseError as exc:
            raise QueryError(str(exc)) from exc
        return [str(row["detail"]) for row in rows]
