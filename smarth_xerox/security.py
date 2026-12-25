from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher, Type as Argon2Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from . import config
from .db import now_iso

SESSION_TTL_HOURS = 12
ARGON2_TIME_COST = 3
ARGON2_MEMORY_COST = 65536  # 64 MiB
ARGON2_PARALLELISM = 4
ARGON2_HASH_LEN = 32
ARGON2_SALT_LEN = 16
_ARGON2 = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST,
    parallelism=ARGON2_PARALLELISM,
    hash_len=ARGON2_HASH_LEN,
    salt_len=ARGON2_SALT_LEN,
    type=Argon2Type.ID,
)

SCRYPT_N, SCRYPT_R, SCRYPT_P = 1 << 15, 8, 3
SCRYPT_MAXMEM = 64 * 1024 * 1024
_LEGACY_SCRYPT_PARAMS = (1 << 14, 8, 1)
_CURRENT_SCRYPT_PARAMS = (SCRYPT_N, SCRYPT_R, SCRYPT_P)
# A dummy verifier performs comparable Argon2id work for nonexistent/disabled accounts.
# It is never accepted for authentication.
DUMMY_PASSWORD_HASH = _ARGON2.hash("dummy-timing-constant-never-accepted-verifier")


def random_token(bytes_count: int = 32) -> str:
    return secrets.token_urlsafe(bytes_count)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def password_hash(password: str) -> str:
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12 to 256 characters.")
    try:
        password.encode("utf-8")
        return _ARGON2.hash(password)
    except UnicodeError as exc:
        raise ValueError("Password contains invalid Unicode.") from exc


def verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or not isinstance(encoded, str) or not 12 <= len(password) <= 256:
        return False
    try:
        password.encode("utf-8")
        if encoded.startswith("$argon2id$"):
            return bool(_ARGON2.verify(encoded, password))
        algorithm, n, r, p, salt_hex, expected_hex = encoded.split("$")
        # Never run database/corruption-supplied KDF costs or output lengths.
        params = (int(n), int(r), int(p))
        if (algorithm != "scrypt" or params not in (_CURRENT_SCRYPT_PARAMS, _LEGACY_SCRYPT_PARAMS)
                or len(salt_hex) != 32 or len(expected_hex) != 128):
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=params[0], r=params[1], p=params[2], dklen=64, maxmem=SCRYPT_MAXMEM,
        )
        return hmac.compare_digest(actual, bytes.fromhex(expected_hex))
    except (VerifyMismatchError, VerificationError, InvalidHashError, ValueError, TypeError, AttributeError, MemoryError, UnicodeError):
        return False


def needs_password_upgrade(encoded: str) -> bool:
    """Only verified legacy scrypt or outdated Argon2id hashes are upgraded on login."""
    if not isinstance(encoded, str):
        return False
    if encoded.startswith("scrypt$"):
        return True
    if encoded.startswith("$argon2id$"):
        try:
            return bool(_ARGON2.check_needs_rehash(encoded))
        except Exception:
            return False
    return False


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


_REDIS_SLIDING_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry = 1
    if oldest[2] then
        retry = math.max(1, math.ceil((tonumber(oldest[2]) + window_ms - now_ms) / 1000))
    end
    return retry
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return 0
"""


class RedisRateLimiter(RateLimiter):
    """Distributed atomic sliding-window rate limiter in Redis with local/DB fallback."""

    def __init__(self, fallback: RateLimiter | None = None):
        super().__init__()
        self._fallback = fallback or RateLimiter()
        self._script = None

    def reserve(self, limits: list[tuple[str, str, int, int]]) -> int:
        from .cache import CACHE
        client = CACHE.client()
        if client is None:
            return self._fallback.reserve(limits)
        try:
            if self._script is None:
                self._script = client.register_script(_REDIS_SLIDING_LUA)
            now_ms = int(time.time() * 1000)
            retry = 0
            for scope, key, limit, window in sorted(limits):
                rkey = f"bq:rl:{digest(f'{scope}:{key}')}"
                member = f"{now_ms}:{secrets.token_hex(6)}"
                wait = int(CACHE._breaker.call(
                    lambda k=rkey, m=member, l=limit, w=window: self._script(
                        keys=[k], args=[now_ms, w * 1000, l, m]
                    )
                ))
                if wait > 0:
                    retry = max(retry, wait)
            return retry
        except Exception:
            return self._fallback.reserve(limits)

    def clear(self, scope: str, key: str) -> None:
        self._fallback.clear(scope, key)
        from .cache import CACHE
        client = CACHE.client()
        if client is not None:
            try:
                CACHE._breaker.call(lambda: client.delete(f"bq:rl:{digest(f'{scope}:{key}')}"))
            except Exception:
                pass


def issue_session(conn, user_id: str) -> tuple[str, str, str]:
    session_token, csrf_token = random_token(), random_token(24)
    now = now_iso()
    expiry = (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO sessions(token_hash, csrf_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
        (digest(session_token), digest(csrf_token), user_id, expiry, now, now),
    )
    return session_token, csrf_token, expiry


def rotate_session(conn, old_token: str | None, user_id: str) -> tuple[str, str, str]:
    if old_token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ? AND user_id = ?", (digest(old_token), user_id))
    return issue_session(conn, user_id)


def session_user(conn, session_token: str | None) -> dict | None:
    if not session_token or not session_token.isascii() or not 32 <= len(session_token) <= 128:
        return None
    now = datetime.now(timezone.utc)
    now_str = now.isoformat(timespec="seconds")
    idle_minutes = max(5, getattr(config, "SESSION_IDLE_MINUTES", 240))
    idle_cutoff = (now - timedelta(minutes=idle_minutes)).isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT u.id, u.email, u.name, u.global_role, s.csrf_hash, s.expires_at, s.created_at, s.last_seen_at "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ? AND coalesce(s.last_seen_at, s.created_at) > ? AND u.disabled = 0",
        (digest(session_token), now_str, idle_cutoff),
    ).fetchone()
    if not row:
        return None
    last_seen = row["last_seen_at"] or row["created_at"]
    refresh_cutoff = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
    if last_seen < refresh_cutoff:
        try:
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (now_str, digest(session_token)))
        except Exception:
            pass
    return dict(row)


def list_user_sessions(conn, user_id: str, current_token: str | None) -> list[dict]:
    now_str = now_iso()
    current_hash = digest(current_token) if current_token else ""
    rows = conn.execute(
        "SELECT token_hash, created_at, coalesce(last_seen_at, created_at) AS last_seen_at, expires_at "
        "FROM sessions WHERE user_id = ? AND expires_at > ? ORDER BY created_at DESC",
        (user_id, now_str),
    ).fetchall()
    return [{
        "id": row["token_hash"][:12],
        "current": safe_equal(row["token_hash"], current_hash) if current_hash else False,
        "created_at": row["created_at"],
        "last_seen_at": row["last_seen_at"],
        "expires_at": row["expires_at"],
    } for row in rows]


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
