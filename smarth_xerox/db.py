from __future__ import annotations

import sqlite3
import uuid
from functools import wraps
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import config


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_pool = None


def connect(database: str | Path | None = None) -> sqlite3.Connection:
    if config.DATABASE_URL and database is None:
        global _pool
        if _pool is None:
            from .postgres import Pool
            _pool = Pool(config.DATABASE_URL)
        return _pool.connect()
    path = str(database or config.DATABASE)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def migrate(database: str | Path | None = None) -> None:
    conn = connect(database)
    postgres = not isinstance(conn, sqlite3.Connection)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        directory = Path(__file__).resolve().parents[1] / "migrations"
        scripts = sorted(directory.glob("*.sql")) + (sorted((directory / "postgres").glob("*.sql")) if postgres else [])
        done = {row[0] for row in conn.execute("SELECT name FROM schema_migrations").fetchall()}
        for migration in (script for script in scripts if script.name not in done):
            # Recheck while holding the write lock. Two processes starting
            # together must not both attempt the same schema migration.
            with atomic(conn):
                if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (migration.name,)).fetchone():
                    continue
                buffer = ""
                for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                    buffer += line
                    if sqlite3.complete_statement(buffer):
                        if postgres:
                            _run_on_postgres(conn, buffer, shared=migration.parent == directory)
                        else:
                            conn.execute(buffer)
                        buffer = ""
                if buffer.strip():
                    raise ValueError(f"Incomplete SQL statement in migration {migration.name}")
                conn.execute("INSERT INTO schema_migrations(name, applied_at) VALUES (?, ?)",
                             (migration.name, now_iso()))
    finally:
        conn.close()


def _run_on_postgres(conn, statement: str, shared: bool) -> None:
    from .postgres import translate_schema
    statement = translate_schema(statement) if shared else statement
    if statement:
        conn.raw(statement)


@contextmanager
def transaction(database: str | Path | None = None, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    conn = connect(database)
    try:
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def atomic(conn: sqlite3.Connection, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    # Domain functions can uphold their own invariants when invoked from CLI,
    # tests, or existing HTTP transactions without committing their caller's work.
    savepoint = "smx_" + uuid.uuid4().hex if conn.in_transaction else None
    conn.execute(f"SAVEPOINT {savepoint}" if savepoint else ("BEGIN IMMEDIATE" if immediate else "BEGIN"))
    try:
        yield conn
        if savepoint:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        else:
            conn.commit()
    except BaseException:
        if savepoint:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        else:
            conn.rollback()
        raise


def atomic_operation(func):
    """Serialize a domain mutation, preserving an existing enclosing transaction."""
    @wraps(func)
    def wrapped(conn, *args, **kwargs):
        with atomic(conn):
            return func(conn, *args, **kwargs)
    return wrapped


def row_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None
