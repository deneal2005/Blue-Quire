"""One JSON line per event, and response times worked out from those lines."""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone

# Words that may appear in a log. Anything else in an address can be a shop name,
# a ticket or a secret, so it is written as ":id".
_WORDS = frozenset("""api public auth admin super-admin agent payments webhooks health live maintenance static shops drafts documents
    parts quote orders payment cancel upi-paid settings preview replace default-shop razorpay verify login logout me signup reset password
    two-step dashboard billing staff audit notifications read read-all agents jobs queue reports refunds print-jobs heartbeat pair document
    printers printer auto-configure status qr platform pricing legal track analytics activity plans""".split())


def route_name(path: str) -> str:
    parts = [part for part in path.split("/") if part][:10]
    if parts[:1] != ["api"]:
        return "page" if len(parts) < 2 else "static" if parts[0] == "static" else "other"
    return "/".join(part if part in _WORDS else ":id" for part in parts)


class JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {"time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                 "level": record.levelname, "logger": record.name, "message": record.getMessage(), **getattr(record, "fields", {})}
        return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))


def latency_report(lines) -> list[dict]:
    """P50, P95 and P99 for each route, slowest first, from the app's own log lines."""
    times: dict[str, list[float]] = {}
    failures: dict[str, int] = {}
    for line in lines:
        try:
            entry = json.loads(line[line.index("{"):])
            route, spent, status = f"{entry['method']} {entry['route']}", float(entry["duration_ms"]), int(entry["status"])
        except (ValueError, KeyError, TypeError):
            continue
        times.setdefault(route, []).append(spent)
        failures[route] = failures.get(route, 0) + (status >= 500)
    rows = []
    for route, values in times.items():
        values.sort()
        at = lambda share: values[min(len(values), max(1, math.ceil(len(values) * share))) - 1]
        rows.append({"route": route, "requests": len(values), "errors": failures[route], "p50": at(.5), "p95": at(.95), "p99": at(.99)})
    return sorted(rows, key=lambda row: -row["p95"])
