"""Structured JSON logging, OpenTelemetry tracing, P50/P95/P99 metrics, and alerting."""
from __future__ import annotations

import contextvars
import json
import logging
import math
import threading
import time
import urllib.request
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from . import config

_REQUEST_CONTEXT: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar("smx_request_context", default={})
_TRACER_INITIALIZED = False
_TRACER_LOCK = threading.Lock()
_PROPAGATOR = TraceContextTextMapPropagator()

_EXTRA_LOG_FIELDS = ("request_id", "method", "route", "status", "duration_ms", "shop_id", "event", "severity")


def current_trace_ids() -> tuple[str, str]:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    return "", ""


@contextmanager
def request_context(**fields: str):
    current = dict(_REQUEST_CONTEXT.get())
    current.update({k: v for k, v in fields.items() if v is not None})
    token = _REQUEST_CONTEXT.set(current)
    try:
        yield current
    finally:
        _REQUEST_CONTEXT.reset(token)


class JsonFormatter(logging.Formatter):
    """Emit one compact JSON object per log record without secrets or PII."""

    def format(self, record: logging.LogRecord) -> str:
        ctx = _REQUEST_CONTEXT.get()
        trace_id, span_id = current_trace_ids()
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if trace_id:
            payload["trace_id"] = trace_id
            payload["span_id"] = span_id
        for key, value in ctx.items():
            if value:
                payload[key] = value
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        for key in _EXTRA_LOG_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def init_tracing() -> trace.Tracer:
    global _TRACER_INITIALIZED
    with _TRACER_LOCK:
        if not _TRACER_INITIALIZED:
            provider = TracerProvider(resource=Resource.create({"service.name": config.OTEL_SERVICE_NAME}))
            trace.set_tracer_provider(provider)
            _TRACER_INITIALIZED = True
    return trace.get_tracer("smarth_xerox")


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    handler = logging.StreamHandler()
    if getattr(config, "LOG_FORMAT", "json") == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.handlers = [handler]
    init_tracing()


def extract_context(headers):
    carrier = {}
    if headers:
        for key in ("traceparent", "tracestate"):
            val = headers.get(key)
            if isinstance(val, str) and val:
                carrier[key] = val
    return _PROPAGATOR.extract(carrier)


@contextmanager
def trace_span(name: str, *, kind: SpanKind = SpanKind.INTERNAL, attributes: dict | None = None, parent_context=None):
    tracer = init_tracing()
    with tracer.start_as_current_span(name, context=parent_context, kind=kind) as span:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            span.record_exception(exc)
            raise


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 3)
    pos = (len(sorted_values) - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = min(len(sorted_values) - 1, lo + 1)
    frac = pos - lo
    return round(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac, 3)


class MetricsRegistry:
    """Thread-safe in-process operational metrics with P50/P95/P99 latency tracking."""

    def __init__(self, window_size: int = 2048):
        self._lock = threading.Lock()
        self._window_size = window_size
        self._started_at = time.monotonic()
        self._requests_total: dict[tuple[str, str, int], int] = {}
        self._errors_5xx = 0
        self._errors_4xx = 0
        self._latencies_all: deque[float] = deque(maxlen=window_size)
        self._latencies_by_route: dict[str, deque[float]] = {}
        self._counters: dict[str, int] = {}
        self._last_alert_at: dict[str, float] = {}

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def observe_request(self, method: str, route: str, status: int, duration_ms: float) -> None:
        alert_5xx = False
        with self._lock:
            key = (method, route, status)
            self._requests_total[key] = self._requests_total.get(key, 0) + 1
            if status >= 500:
                self._errors_5xx += 1
                if self._errors_5xx % 10 == 1:
                    alert_5xx = True
            elif status >= 400:
                self._errors_4xx += 1
            self._latencies_all.append(duration_ms)
            bucket = self._latencies_by_route.get(route)
            if bucket is None:
                bucket = deque(maxlen=self._window_size)
                self._latencies_by_route[route] = bucket
            bucket.append(duration_ms)
        if alert_5xx:
            emit_alert("http_5xx", "warning", {"route": route, "status": status, "total_5xx": self._errors_5xx})

    def snapshot(self) -> dict:
        with self._lock:
            all_sorted = sorted(self._latencies_all)
            routes = {}
            for route, vals in self._latencies_by_route.items():
                s = sorted(vals)
                routes[route] = {
                    "count": len(s),
                    "p50_ms": _percentile(s, 50),
                    "p95_ms": _percentile(s, 95),
                    "p99_ms": _percentile(s, 99),
                }
            total_requests = sum(self._requests_total.values())
            counters = dict(self._counters)
            errors_5xx = self._errors_5xx
            errors_4xx = self._errors_4xx
        return {
            "uptime_seconds": round(time.monotonic() - self._started_at, 2),
            "requests_total": total_requests,
            "errors_4xx_total": errors_4xx,
            "errors_5xx_total": errors_5xx,
            "latency_ms": {
                "p50": _percentile(all_sorted, 50),
                "p95": _percentile(all_sorted, 95),
                "p99": _percentile(all_sorted, 99),
            },
            "routes": routes,
            "counters": counters,
        }

    def prometheus(self, extra_gauges: dict[str, float | int] | None = None) -> str:
        snap = self.snapshot()
        lines = [
            "# HELP blue_quire_uptime_seconds Server uptime in seconds",
            "# TYPE blue_quire_uptime_seconds gauge",
            f"blue_quire_uptime_seconds {snap['uptime_seconds']}",
            "# HELP blue_quire_http_requests_total Total HTTP requests processed",
            "# TYPE blue_quire_http_requests_total counter",
            f"blue_quire_http_requests_total {snap['requests_total']}",
            "# HELP blue_quire_http_errors_5xx_total Total HTTP 5xx responses",
            "# TYPE blue_quire_http_errors_5xx_total counter",
            f"blue_quire_http_errors_5xx_total {snap['errors_5xx_total']}",
            "# HELP blue_quire_http_latency_ms Request latency percentiles in milliseconds",
            "# TYPE blue_quire_http_latency_ms summary",
            f'blue_quire_http_latency_ms{{quantile="0.5"}} {snap["latency_ms"]["p50"]}',
            f'blue_quire_http_latency_ms{{quantile="0.95"}} {snap["latency_ms"]["p95"]}',
            f'blue_quire_http_latency_ms{{quantile="0.99"}} {snap["latency_ms"]["p99"]}',
        ]
        for key, value in snap["counters"].items():
            safe = "".join(c if c.isalnum() or c == "_" else "_" for c in key)
            lines.append(f"blue_quire_{safe}_total {value}")
        for key, value in (extra_gauges or {}).items():
            safe = "".join(c if c.isalnum() or c == "_" else "_" for c in key)
            lines.append(f"blue_quire_{safe} {value}")
        return "\n".join(lines) + "\n"

    def allow_alert(self, name: str, cooldown_seconds: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            last = self._last_alert_at.get(name, 0.0)
            if now - last < cooldown_seconds:
                return False
            self._last_alert_at[name] = now
            return True


METRICS = MetricsRegistry()
_ALERT_LOGGER = logging.getLogger("smarth_xerox.alerts")


def emit_alert(event: str, severity: str = "warning", details: dict | None = None) -> None:
    """Emit structured alert logs and optionally notify an external alert webhook asynchronously."""
    if not METRICS.allow_alert(f"{severity}:{event}"):
        return
    _ALERT_LOGGER.warning("alert event=%s severity=%s", event, severity, extra={"event": event, "severity": severity})
    url = getattr(config, "ALERT_WEBHOOK_URL", "")
    if not url or not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        return
    payload = json.dumps({
        "service": config.OTEL_SERVICE_NAME,
        "env": config.ENV,
        "event": event,
        "severity": severity,
        "details": details or {},
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }).encode("utf-8")

    def _send():
        try:
            req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3):
                pass
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True, name="bq-alert-dispatch").start()
