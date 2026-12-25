from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher, Type
from argon2.exceptions import Argon2Error, InvalidHashError

from .db import now_iso

SESSION_TTL_HOURS = 12
# Argon2id at OWASP's recommended strength: 46 MiB of memory and two passes.
_HASHER = PasswordHasher(time_cost=2, memory_cost=46 * 1024, parallelism=1, hash_len=32, salt_len=16, type=Type.ID)
_ARGON2_PREFIX = "$argon2id$v=19$m=47104,t=2,p=1$"
# Passwords saved before Argon2id. They still work, and are replaced at the next sign-in.
_OLD_SCRYPT_PARAMS = ((1 << 14, 8, 1), (1 << 15, 8, 3))
_SCRYPT_MAXMEM = 64 * 1024 * 1024
# A dummy verifier performs comparable KDF work for nonexistent/disabled accounts.
# It is never accepted for authentication.
DUMMY_PASSWORD_HASH = _ARGON2_PREFIX + "A" * 22 + "$" + "A" * 43


def random_token(bytes_count: int = 32) -> str:
    return secrets.token_urlsafe(bytes_count)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def password_hash(password: str) -> str:
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12 to 256 characters.")
    try:
        return _HASHER.hash(password)
    except UnicodeError as exc:
        raise ValueError("Password contains invalid Unicode.") from exc


def verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or not 12 <= len(password) <= 256 or not isinstance(encoded, str):
        return False
    try:
        # Never run database/corruption-supplied KDF costs or output lengths.
        if encoded.startswith("$"):
            return encoded.startswith(_ARGON2_PREFIX) and len(encoded) == len(DUMMY_PASSWORD_HASH) and _HASHER.verify(encoded, password)
        algorithm, n, r, p, salt_hex, expected_hex = encoded.split("$")
        params = (int(n), int(r), int(p))
        if algorithm != "scrypt" or params not in _OLD_SCRYPT_PARAMS or len(salt_hex) != 32 or len(expected_hex) != 128:
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
                                n=params[0], r=params[1], p=params[2], dklen=64, maxmem=_SCRYPT_MAXMEM)
        return hmac.compare_digest(actual, bytes.fromhex(expected_hex))
    except (Argon2Error, InvalidHashError, ValueError, TypeError, MemoryError):
        return False


def needs_password_upgrade(encoded: str) -> bool:
    """Only verified older hashes are upgraded after a successful password check."""
    return isinstance(encoded, str) and encoded.startswith("scrypt$")


def safe_equal(left: str, right: str) -> bool:
    try:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (AttributeError, UnicodeError):
        return False


class RateLimiter:
    """Thread-safe, bounded sliding-window counter for a single web process.

    All buckets are reserved *before* expensive work. Limits are applied
    atomically so concurrent requests cannot all pass an exhausted window.
    """
    def __init__(self, max_keys: int = 20000, clock=time.monotonic):
        self.max_keys = max_keys
        self.clock = clock
        self.lock = threading.Lock()
        self.buckets: dict[tuple[str, str], tuple[float, deque[float]]] = {}
        self.last_prune = 0.0

    def reserve(self, limits: list[tuple[str, str, int, int]]) -> int:
        """Return zero on acceptance or suggested retry delay in seconds."""
        now = self.clock()
        with self.lock:
            if now - self.last_prune >= 60 or (len(self.buckets) >= self.max_keys and now - self.last_prune >= 1):
                for key, (window, events) in list(self.buckets.items()):
                    while events and events[0] <= now - window:
                        events.popleft()
                    if not events:
                        del self.buckets[key]
                self.last_prune = now
            chosen: dict[tuple[str, str], tuple[float, deque[float]]] = {}
            retry = 0
            for scope, key, limit, window in limits:
                bucket_key = (scope, key)
                bucket = self.buckets.get(bucket_key)
                if bucket is None:
                    bucket = (window, deque())
                _, events = bucket
                while events and events[0] <= now - window:
                    events.popleft()
                if len(events) >= limit:
                    retry = max(retry, math.ceil(events[0] + window - now), 1)
                chosen[bucket_key] = bucket
            if retry:
                return retry
            new_keys = sum(key not in self.buckets for key in chosen)
            if len(self.buckets) + new_keys > self.max_keys:
                # Do not evict live limits (an attacker could rotate keys to reset a bucket).
                return 60
            for key, bucket in chosen.items():
                bucket[1].append(now)
                self.buckets[key] = bucket
        return 0

    def clear(self, scope: str, key: str) -> None:
        with self.lock:
            self.buckets.pop((scope, key), None)


class SharedRateLimiter(RateLimiter):
    """Also count the slower, sensitive limits in PostgreSQL, so that running
    several copies of the server does not multiply the allowed attempts."""

    def __init__(self, connect):
        super().__init__()
        self._connect = connect

    def reserve(self, limits: list[tuple[str, str, int, int]]) -> int:
        retry = super().reserve(limits)
        shared = [] if retry else [item for item in limits if item[3] >= 300]
        if not shared:
            return retry
        conn = self._connect()
        try:
            conn.raw("BEGIN")
            for scope, key, limit, window in sorted(shared):
                row = conn.execute(
                    "INSERT INTO rate_limits(bucket, attempts, ends_at) VALUES (?, 1, now() + ? * interval '1 second') "
                    "ON CONFLICT (bucket) DO UPDATE SET "
                    "attempts = CASE WHEN rate_limits.ends_at <= now() THEN 1 ELSE rate_limits.attempts + 1 END, "
                    "ends_at = CASE WHEN rate_limits.ends_at <= now() THEN excluded.ends_at ELSE rate_limits.ends_at END "
                    "RETURNING attempts, ceil(extract(epoch FROM ends_at - now()))",
                    (digest(f"{scope}:{key}"), window)).fetchone()
                if row[0] > limit:
                    conn.rollback()
                    return max(int(row[1]), 1)
            conn.commit()
            return 0
        finally:
            conn.close()

    def clear(self, scope: str, key: str) -> None:
        super().clear(scope, key)
        conn = self._connect()
        try:
            conn.execute("DELETE FROM rate_limits WHERE bucket = ?", (digest(f"{scope}:{key}"),))
        finally:
            conn.close()


def issue_session(conn, user_id: str) -> tuple[str, str, str]:
    session_token, csrf_token = random_token(), random_token(24)
    expiry = (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO sessions(token_hash, csrf_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
        (digest(session_token), digest(csrf_token), user_id, expiry, now_iso()),
    )
    return session_token, csrf_token, expiry


def session_user(conn, session_token: str | None) -> dict | None:
    if not session_token or not session_token.isascii() or not 32 <= len(session_token) <= 128:
        return None
    row = conn.execute(
        "SELECT u.id, u.email, u.name, u.global_role, s.csrf_hash, s.expires_at "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0",
        (digest(session_token), now_iso()),
    ).fetchone()
    return dict(row) if row else None


def has_permission(user: dict, membership: dict | None, permission: str) -> bool:
    if user.get("global_role") == "super_admin":
        return True
    if not membership:
        return False
    if membership.get("role") == "owner":
        return True
    permissions = membership.get("permissions", {})
    return isinstance(permissions, dict) and permissions.get(permission) is True


def csrf_valid(user: dict, submitted: str | None) -> bool:
    return bool(submitted and submitted.isascii() and 24 <= len(submitted) <= 128
                and safe_equal(digest(submitted), user.get("csrf_hash", "")))


def verify_razorpay_callback(order_id: str, payment_id: str, signature: str, secret: str) -> bool:
    if not all(isinstance(value, str) and value for value in (order_id, payment_id, signature, secret)):
        return False
    try:
        expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    except UnicodeError:
        return False
    return safe_equal(expected, signature)


def verify_razorpay_webhook(raw_body: bytes, signature: str, secret: str) -> bool:
    if not raw_body or not signature or not secret:
        return False
    try:
        expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    except UnicodeError:
        return False
    return safe_equal(expected, signature)
