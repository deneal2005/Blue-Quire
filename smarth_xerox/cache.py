"""Redis-backed cache with bounded in-memory TTL fallback and O(1) namespace invalidation."""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict

import redis

from . import config
from .observability import METRICS
from .resilience import CircuitBreaker, CircuitOpenError


class _LocalTTLCache:
    """Thread-safe bounded LRU+TTL cache for single-instance or Redis-fallback operation."""

    def __init__(self, max_entries: int = 1024, max_bytes: int = 32 * 1024 * 1024):
        self._lock = threading.Lock()
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._total_bytes = 0
        self._data: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    def get(self, key: str) -> bytes | None:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._remove_locked(key)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: bytes, ttl_seconds: int) -> None:
        if ttl_seconds <= 0 or len(value) > self._max_bytes // 2:
            return
        expires_at = time.monotonic() + ttl_seconds
        with self._lock:
            if key in self._data:
                self._remove_locked(key)
            self._data[key] = (expires_at, value)
            self._total_bytes += len(value)
            while len(self._data) > self._max_entries or self._total_bytes > self._max_bytes:
                oldest_key = next(iter(self._data))
                self._remove_locked(oldest_key)

    def delete(self, key: str) -> None:
        with self._lock:
            self._remove_locked(key)

    def incr(self, key: str, ttl_seconds: int = 86400) -> int:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            current = 0
            if entry is not None and entry[0] > now:
                try:
                    current = int(entry[1].decode("ascii"))
                except (ValueError, UnicodeDecodeError):
                    current = 0
            next_val = current + 1
            raw = str(next_val).encode("ascii")
            if key in self._data:
                self._remove_locked(key)
            self._data[key] = (now + ttl_seconds, raw)
            self._total_bytes += len(raw)
            return next_val

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._total_bytes = 0

    def _remove_locked(self, key: str) -> None:
        entry = self._data.pop(key, None)
        if entry is not None:
            self._total_bytes = max(0, self._total_bytes - len(entry[1]))


class CacheBackend:
    """Unified Redis + fallback cache protected by a circuit breaker."""

    def __init__(self):
        self._local = _LocalTTLCache()
        self._breaker = CircuitBreaker("redis", failure_threshold=4, recovery_seconds=20.0)
        self._lock = threading.Lock()
        self._redis_url = ""
        self._client: redis.Redis | None = None

    def client(self) -> redis.Redis | None:
        url = getattr(config, "REDIS_URL", "")
        if not url:
            return None
        with self._lock:
            if self._client is None or self._redis_url != url:
                timeout = getattr(config, "REDIS_TIMEOUT_SECONDS", 1.5)
                self._client = redis.Redis.from_url(
                    url,
                    decode_responses=False,
                    socket_connect_timeout=timeout,
                    socket_timeout=timeout,
                    health_check_interval=30,
                    max_connections=32,
                )
                self._redis_url = url
            return self._client

    def _namespace(self) -> str:
        db_id = getattr(config, "DATABASE_URL", "") or str(getattr(config, "DATABASE", "default"))
        # Short deterministic hash keeps keys compact and isolates test databases.
        import hashlib
        return hashlib.sha256(db_id.encode("utf-8")).hexdigest()[:12]

    def _full_key(self, key: str) -> str:
        return f"bq:{self._namespace()}:{key}"

    def get_bytes(self, key: str) -> bytes | None:
        full_key = self._full_key(key)
        client = self.client()
        if client is not None:
            try:
                value = self._breaker.call(lambda: client.get(full_key))
                if value is not None:
                    METRICS.inc("cache_hits")
                    return value
                METRICS.inc("cache_misses")
                return None
            except (CircuitOpenError, redis.RedisError, OSError):
                METRICS.inc("cache_redis_fallback")
        value = self._local.get(full_key)
        METRICS.inc("cache_hits" if value is not None else "cache_misses")
        return value

    def set_bytes(self, key: str, value: bytes, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        full_key = self._full_key(key)
        self._local.set(full_key, value, ttl_seconds)
        client = self.client()
        if client is not None:
            try:
                self._breaker.call(lambda: client.setex(full_key, ttl_seconds, value))
            except (CircuitOpenError, redis.RedisError, OSError):
                METRICS.inc("cache_redis_fallback")

    def delete(self, key: str) -> None:
        full_key = self._full_key(key)
        self._local.delete(full_key)
        client = self.client()
        if client is not None:
            try:
                self._breaker.call(lambda: client.delete(full_key))
            except (CircuitOpenError, redis.RedisError, OSError):
                pass

    def get_json(self, key: str):
        raw = self.get_bytes(key)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def set_json(self, key: str, value, ttl_seconds: int) -> None:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.set_bytes(key, raw, ttl_seconds)

    def version(self, scope: str) -> int:
        raw = self.get_bytes(f"ver:{scope}")
        if raw is None:
            return 0
        try:
            return int(raw.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return 0

    def bump(self, scope: str) -> int:
        full_key = self._full_key(f"ver:{scope}")
        local_val = self._local.incr(full_key, ttl_seconds=86400 * 7)
        client = self.client()
        if client is not None:
            try:
                def _incr():
                    pipe = client.pipeline()
                    pipe.incr(full_key)
                    pipe.expire(full_key, 86400 * 7)
                    return pipe.execute()[0]
                return int(self._breaker.call(_incr))
            except (CircuitOpenError, redis.RedisError, OSError):
                pass
        return local_val

    def ping(self) -> tuple[bool, str]:
        client = self.client()
        if client is None:
            return True, "local_memory"
        try:
            ok = bool(self._breaker.call(client.ping))
            return ok, "redis"
        except (CircuitOpenError, redis.RedisError, OSError):
            return False, "redis_unavailable"

    def clear_local(self) -> None:
        self._local.clear()

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None


CACHE = CacheBackend()


def invalidate_shop(shop_id: str, slug: str | None = None) -> None:
    CACHE.bump(f"shop:{shop_id}")
    if slug:
        CACHE.delete(f"public_shop:{slug}")
    CACHE.bump("platform")


def invalidate_platform() -> None:
    CACHE.bump("platform")
    CACHE.delete("default_shop")
    CACHE.delete("pricing_page")
