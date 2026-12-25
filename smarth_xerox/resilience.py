"""Resilience primitives: thread-safe circuit breaker and bounded retries with jitter."""
from __future__ import annotations

import random
import threading
import time
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")


class CircuitOpenError(RuntimeError):
    """Raised when a dependency circuit breaker is open."""


class CircuitBreaker:
    """Thread-safe three-state circuit breaker (closed -> open -> half-open)."""

    def __init__(self, name: str, *, failure_threshold: int = 5, recovery_seconds: float = 30.0,
                 half_open_max_calls: int = 1, clock=time.monotonic):
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_seconds = max(1.0, recovery_seconds)
        self.half_open_max_calls = max(1, half_open_max_calls)
        self._clock = clock
        self._lock = threading.Lock()
        self._state = "closed"
        self._failures = 0
        self._opened_at = 0.0
        self._half_open_in_flight = 0

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "open" and self._clock() - self._opened_at >= self.recovery_seconds:
                return "half_open"
            return self._state

    def allow(self) -> bool:
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if self._clock() - self._opened_at < self.recovery_seconds:
                    return False
                self._state = "half_open"
                self._half_open_in_flight = 0
            if self._half_open_in_flight >= self.half_open_max_calls:
                return False
            self._half_open_in_flight += 1
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._state = "closed"
            self._half_open_in_flight = 0

    def record_failure(self) -> str:
        with self._lock:
            self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
            self._failures += 1
            if self._state == "half_open" or self._failures >= self.failure_threshold:
                self._state = "open"
                self._opened_at = self._clock()
            return self._state

    def call(self, func: Callable[[], T], *, count_failure: Callable[[Exception], bool] | None = None) -> T:
        if not self.allow():
            raise CircuitOpenError(f"Circuit breaker '{self.name}' is open.")
        try:
            result = func()
        except Exception as exc:
            if count_failure is None or count_failure(exc):
                self.record_failure()
            else:
                self.record_success()
            raise
        self.record_success()
        return result


def retry_with_backoff(
    func: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.2,
    max_delay: float = 3.0,
    retry_on: tuple[type[BaseException], ...] = (OSError, TimeoutError, ConnectionError),
    should_retry: Callable[[BaseException], bool] | None = None,
    sleep=time.sleep,
) -> T:
    """Execute `func` with exponential backoff and full jitter on transient failures."""
    attempts = max(1, attempts)
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            return func()
        except retry_on as exc:
            last_error = exc
            if attempt >= attempts - 1 or (should_retry is not None and not should_retry(exc)):
                raise
            cap = min(max_delay, base_delay * (2 ** attempt))
            sleep(random.uniform(0.0, cap))
    assert last_error is not None
    raise last_error


def retry_delay(attempt: int, *, base_delay: float = 1.0, max_delay: float = 300.0) -> float:
    """Calculate exponential backoff delay with full jitter for background jobs."""
    cap = min(max_delay, base_delay * (2 ** max(0, attempt)))
    return random.uniform(cap * 0.5, cap)
