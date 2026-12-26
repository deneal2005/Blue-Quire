from __future__ import annotations

import atexit
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Iterator

from . import config


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_postgres(conn) -> bool:
    return bool(getattr(conn, "_is_postgres", False))


class PooledSQLiteConnection:
    """Thread-safe pooled sqlite3 connection wrapper that preserves sqlite3 semantics."""
    _is_postgres = False

    def __init__(self, raw: sqlite3.Connection, release):
        self._raw = raw
        self._release = release

    def __getattr__(self, name: str):
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return getattr(self._raw, name)

    @property
    def in_transaction(self) -> bool:
        return self._raw.in_transaction if self._raw is not None else False

    def execute(self, sql, parameters=()):
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return self._raw.execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return self._raw.executemany(sql, seq_of_parameters)

    def commit(self):
        if self._raw is not None:
            self._raw.commit()

    def rollback(self):
        if self._raw is not None:
            self._raw.rollback()

    def close(self):
        raw, self._raw = self._raw, None
        if raw is not None:
            self._release(raw)

    def __enter__(self):
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        self._raw.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._raw is not None:
            return self._raw.__exit__(exc_type, exc_val, exc_tb)
        return False

    def __del__(self):
        raw, self._raw = self._raw, None
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass


class _SQLitePool:
    """Lightweight per-path connection pool for file-backed SQLite databases."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, int], list[tuple[float, int | None, sqlite3.Connection]]] = {}

    @staticmethod
    def _inode(path: str) -> int | None:
        try:
            return os.stat(path).st_ino
        except OSError:
            return None

    @staticmethod
    def _open(path: str) -> sqlite3.Connection:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA cache_size = -16000")
        conn.execute("PRAGMA temp_store = MEMORY")
        return conn

    def connect(self, path: str) -> PooledSQLiteConnection:
        resolved = str(Path(path).resolve())
        key = (resolved, os.getpid())
        current_ino = self._inode(resolved)
        now = time.monotonic()
        stale: list[sqlite3.Connection] = []
        chosen: sqlite3.Connection | None = None
        with self._lock:
            bucket = self._idle.get(key)
            while bucket:
                since, ino, raw = bucket.pop()
                if now - since <= 30.0 and current_ino is not None and ino == current_ino:
                    chosen = raw
                    break
                stale.append(raw)
        for raw in stale:
            try:
                raw.close()
            except Exception:
                pass
        if chosen is None:
            chosen = self._open(resolved)
        return PooledSQLiteConnection(chosen, lambda raw: self._give_back(resolved, raw))

    def _give_back(self, resolved: str, raw: sqlite3.Connection) -> None:
        keep = False
        try:
            if raw.in_transaction:
                raw.rollback()
            keep = True
        except sqlite3.Error:
            pass
        key = (resolved, os.getpid())
        ino = self._inode(resolved) if keep else None
        max_idle = max(1, getattr(config, "DB_POOL_IDLE", 8))
        dropped: sqlite3.Connection | None = raw
        if keep and ino is not None:
            with self._lock:
                bucket = self._idle.setdefault(key, [])
                if len(bucket) < max_idle:
                    bucket.append((time.monotonic(), ino, raw))
                    dropped = None
        if dropped is not None:
            try:
                dropped.close()
            except Exception:
                pass

    def stats(self) -> dict[str, int | str]:
        with self._lock:
            idle_count = sum(len(items) for items in self._idle.values())
            return {"backend": "sqlite", "idle": idle_count, "paths": len(self._idle)}

    def close_all(self) -> None:
        with self._lock:
            buckets, self._idle = list(self._idle.values()), {}
        for bucket in buckets:
            for _, _, raw in bucket:
                try:
                    raw.close()
                except Exception:
                    pass


_pool = None
_sqlite_pool = _SQLitePool()


def close_pools() -> None:
    global _pool
    _sqlite_pool.close_all()
    if _pool is not None:
        _pool.close()


atexit.register(close_pools)


def pool_stats() -> dict[str, int | str]:
    if config.DATABASE_URL and _pool is not None:
        return _pool.stats()
    return _sqlite_pool.stats()


def db_cache_stamp(conn) -> str:
    """Return a database change stamp so caches never serve stale rows after raw SQL writes."""
    if conn is None:
        return "0"
    if is_postgres(conn):
        from .postgres import write_epoch
        return f"pg:{write_epoch()}"
    raw = getattr(conn, "_raw", getattr(conn, "_conn", conn))
    try:
        dv = raw.execute("PRAGMA data_version").fetchone()[0]
        tc = getattr(raw, "total_changes", 0)
        return f"{dv}:{tc}"
    except Exception:
        return "0"


def connect(database: str | Path | None = None) -> sqlite3.Connection:
    if config.DATABASE_URL and database is None:
        global _pool
        if _pool is None:
            from .postgres import Pool
            _pool = Pool(config.DATABASE_URL)
        return _pool.connect()
    path = str(database or config.DATABASE)
    if path == ":memory:":
        conn = sqlite3.connect(path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn
    return _sqlite_pool.connect(path)


def migrate(database: str | Path | None = None) -> None:
    conn = connect(database)
    postgres = is_postgres(conn)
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
