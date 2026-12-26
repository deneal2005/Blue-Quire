"""Run the application's SQL on PostgreSQL.

The rest of the code is written once, in the SQLite dialect. This module gives
it a connection that behaves like sqlite3's for the features it uses: `?`
parameters, rows readable by name or number, and sqlite3's exception classes.
It is used only when SMX_DATABASE_URL is set.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from functools import lru_cache

import psycopg
from psycopg import errors
from psycopg.adapt import Dumper, Loader
from psycopg.pq import TransactionStatus

# SQLite allows one writer at a time, and the domain code relies on that when it
# checks a limit and then writes. A transaction-scoped lock keeps that promise.
_WRITE_LOCK = 7_310_001
_WAIT = "10s"
_MAX_IDLE = 8
_WRITE_EPOCH = 0
_WRITE_EPOCH_LOCK = threading.Lock()


def _bump_write_epoch() -> None:
    global _WRITE_EPOCH
    with _WRITE_EPOCH_LOCK:
        _WRITE_EPOCH += 1


def write_epoch() -> int:
    with _WRITE_EPOCH_LOCK:
        return _WRITE_EPOCH


class _BoolAsInteger(Dumper):
    oid = psycopg.adapters.types["int8"].oid

    def dump(self, obj):
        return b"1" if obj else b"0"


class _BooleanLoader(Loader):
    def load(self, data):
        return int(bytes(data) == b"t")


class _NumericLoader(Loader):
    def load(self, data):
        text = bytes(data).decode()
        return float(text) if "." in text else int(text)


class Row:
    __slots__ = ("_names", "_values")

    def __init__(self, names, values):
        self._names, self._values = names, values

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return self._values[self._names.index(key)]
            except ValueError:
                raise IndexError("No item with that key") from None
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def keys(self):
        return list(self._names)


def _rows(cursor):
    names = tuple(column.name for column in cursor.description or ())
    return lambda values: Row(names, tuple(values))


_TOKEN = re.compile(r"('(?:[^']|'')*')")


@lru_cache(maxsize=2048)
def translate(sql: str) -> str:
    """SQLite text to a psycopg query. String literals are left alone."""
    ignore = re.search(r"\bINSERT OR IGNORE\b", sql) is not None
    parts = _TOKEN.split(sql)
    for index in range(0, len(parts), 2):
        text = parts[index].replace("%", "%%").replace("INSERT OR IGNORE", "INSERT")
        text = re.sub(r"([\w.]+)\s*=\s*\?\s+COLLATE NOCASE", r"lower(\1) = lower(?)", text)
        text = re.sub(r"\bLIKE\b", "ILIKE", text)
        text = re.sub(r"\browid\b", "seq", text)
        text = re.sub(r"(?<![:\w]):([a-z_]+)", r"%(\1)s", text)
        parts[index] = text.replace("?", "%s")
    for index in range(1, len(parts), 2):
        parts[index] = parts[index].replace("%", "%%")
    return "".join(parts) + (" ON CONFLICT DO NOTHING" if ignore else "")


def translate_schema(statement: str) -> str | None:
    """Convert one migration statement, or None when it only repairs old SQLite data."""
    if "json_set(" in statement or "strftime(" in statement:
        return None
    parts = _TOKEN.split(re.sub(r"--[^\n]*", "", statement))
    for index in range(0, len(parts), 2):
        text = parts[index].replace("COLLATE NOCASE", "")
        # Compare text byte by byte, as SQLite does: timestamps rely on it.
        text = re.sub(r"\bTEXT\b", 'TEXT COLLATE "C"', text)
        text = re.sub(r"\bINTEGER\b", "BIGINT", text)
        parts[index] = re.sub(r"\bBLOB\b", "BYTEA", text)
    return "".join(parts)


def _translated(error: psycopg.Error) -> Exception:
    if isinstance(error, errors.IntegrityError):
        return sqlite3.IntegrityError("constraint failed")
    if isinstance(error, errors.DataError):
        return ValueError("Some text or numbers in this request cannot be stored.")
    return sqlite3.OperationalError(type(error).__name__)


class Connection:
    _is_postgres = True

    def __init__(self, raw, release):
        self._raw, self._release = raw, release

    @property
    def in_transaction(self) -> bool:
        return self._raw.info.transaction_status != TransactionStatus.IDLE

    def execute(self, sql, parameters=()):
        verb = sql.lstrip()[:7].upper()
        if verb.startswith(("INSERT", "UPDATE", "DELETE", "ALTER ", "CREATE", "DROP ")):
            _bump_write_epoch()
        try:
            if sql == "BEGIN IMMEDIATE":
                self._raw.execute(f"BEGIN; SET LOCAL lock_timeout = '{_WAIT}'; SELECT pg_advisory_xact_lock({_WRITE_LOCK})")
                return None
            if sql == "BEGIN":
                return self._raw.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            return self._raw.execute(translate(sql), parameters)
        except psycopg.Error as error:
            if sql.startswith("BEGIN") and self.in_transaction:
                self.rollback()
            raise _translated(error) from error

    def raw(self, sql):
        _bump_write_epoch()
        try:
            self._raw.execute(sql)
        except psycopg.Error as error:
            raise sqlite3.OperationalError(str(error)) from error

    def _end(self, command):
        if self.in_transaction:
            try:
                self._raw.execute(command)
            except psycopg.Error as error:
                raise _translated(error) from error

    def commit(self):
        self._end("COMMIT")

    def rollback(self):
        self._end("ROLLBACK")

    def close(self):
        raw, self._raw = self._raw, None
        if raw is not None:
            self._release(raw)

    def __enter__(self):
        return self

    def __exit__(self, kind, _error, _trace):
        self.rollback() if kind else self.commit()


class Pool:
    """Bounded thread-safe PostgreSQL connection pool with health checks and metrics."""

    def __init__(self, url: str, *, max_size: int | None = None, max_idle: int | None = None,
                 wait_timeout: float = 10.0, **options):
        from . import config
        self._url, self._options = url, options
        self._max_size = max(1, max_size if max_size is not None else getattr(config, "DB_POOL_MAX", 24))
        self._max_idle = max(1, min(self._max_size, max_idle if max_idle is not None else getattr(config, "DB_POOL_IDLE", _MAX_IDLE)))
        self._wait_timeout = wait_timeout
        self._statement_timeout_ms = getattr(config, "DB_STATEMENT_TIMEOUT_MS", 15000)
        self._idle: list[tuple[float, psycopg.Connection]] = []
        self._active = 0
        self._cond = threading.Condition()

    def _open(self):
        raw = psycopg.connect(self._url, autocommit=True, prepare_threshold=None, connect_timeout=10,
                              row_factory=_rows, **self._options)
        raw.adapters.register_dumper(bool, _BoolAsInteger)
        raw.adapters.register_loader("bool", _BooleanLoader)
        raw.adapters.register_loader("numeric", _NumericLoader)
        try:
            raw.execute(f"SET statement_timeout = {int(self._statement_timeout_ms)}")
        except psycopg.Error:
            pass
        return raw

    def _give_back(self, raw):
        keep = False
        try:
            if raw.info.transaction_status != TransactionStatus.IDLE:
                raw.execute("ROLLBACK")
            keep = True
        except psycopg.Error:
            pass
        with self._cond:
            self._active = max(0, self._active - 1)
            if keep and len(self._idle) < self._max_idle:
                self._idle.append((time.monotonic(), raw))
                raw = None
            self._cond.notify()
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass

    def connect(self) -> Connection:
        deadline = time.monotonic() + self._wait_timeout
        with self._cond:
            while self._active >= self._max_size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise sqlite3.OperationalError("database connection pool exhausted")
                self._cond.wait(remaining)
            self._active += 1
        while True:
            with self._cond:
                since, raw = self._idle.pop() if self._idle else (0.0, None)
            if raw is None:
                break
            if time.monotonic() - since < 10:
                return Connection(raw, self._give_back)
            try:  # It may have been dropped while this server was asleep.
                raw.execute("SELECT 1")
                return Connection(raw, self._give_back)
            except psycopg.Error:
                try:
                    raw.close()
                except Exception:
                    pass
        try:
            return Connection(self._open(), self._give_back)
        except psycopg.Error as error:
            with self._cond:
                self._active = max(0, self._active - 1)
                self._cond.notify()
            raise sqlite3.OperationalError("database unavailable") from error

    def stats(self) -> dict[str, int]:
        with self._cond:
            return {"backend": "postgres", "active": self._active, "idle": len(self._idle), "max_size": self._max_size}

    def close(self):
        with self._cond:
            idle, self._idle = self._idle, []
        for _, raw in idle:
            try:
                raw.close()
            except Exception:
                pass
