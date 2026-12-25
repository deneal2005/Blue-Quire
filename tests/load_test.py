#!/usr/bin/env python3
"""Concurrent HTTP load test measuring RPS, error rates, and P50/P95/P99 latency.

In isolated mode, simulates multiple distinct client IPs via `X-Forwarded-For`
(with `SMX_TRUSTED_PROXY_CIDRS=127.0.0.1/32`) so server throughput and concurrency
are measured accurately without single-IP rate limiting triggering on the test harness,
while also running a single-IP burst check to verify 429 throttling protection.
"""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as server_app
from smarth_xerox import config
from smarth_xerox.accounts import DEFAULT_SETTINGS, save_setting, setup_shop
from smarth_xerox.db import connect, migrate


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return round(sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac, 2)


def run_stage(
    base_url: str,
    path: str,
    base_headers: dict[str, str],
    requests_total: int,
    concurrency: int,
    *,
    distinct_client_ips: bool = False,
    expect_rate_limit: bool = False,
) -> dict:
    parsed = urlsplit(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    per_worker = max(1, requests_total // concurrency)
    latencies: list[float] = []
    statuses: dict[int, int] = {}
    errors = 0
    bytes_total = 0
    lock = threading.Lock()
    barrier = threading.Barrier(concurrency)

    def worker(worker_idx: int):
        nonlocal errors, bytes_total
        req_headers = dict(base_headers)
        if distinct_client_ips:
            req_headers["X-Forwarded-For"] = f"198.51.100.{(worker_idx % 250) + 1}"
        barrier.wait()
        for _ in range(per_worker):
            t0 = time.perf_counter()
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=10)
                conn.request("GET", path, headers=req_headers)
                resp = conn.getresponse()
                body = resp.read()
                dt_ms = (time.perf_counter() - t0) * 1000.0
                with lock:
                    latencies.append(dt_ms)
                    statuses[resp.status] = statuses.get(resp.status, 0) + 1
                    bytes_total += len(body)
                    if resp.status >= 400 and not (expect_rate_limit and resp.status == 429):
                        errors += 1
            except Exception:
                with lock:
                    errors += 1
            finally:
                if conn is not None:
                    conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(concurrency)]
    t_start = time.perf_counter()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    elapsed = max(1e-6, time.perf_counter() - t_start)
    sorted_dts = sorted(latencies)
    completed = len(latencies)
    return {
        "path": path,
        "concurrency": concurrency,
        "requests": per_worker * concurrency,
        "completed": completed,
        "errors": errors,
        "error_rate_pct": round((errors / max(1, per_worker * concurrency)) * 100.0, 2),
        "rps": round(completed / elapsed, 1),
        "p50_ms": _percentile(sorted_dts, 50),
        "p95_ms": _percentile(sorted_dts, 95),
        "p99_ms": _percentile(sorted_dts, 99),
        "max_ms": round(sorted_dts[-1], 2) if sorted_dts else 0.0,
        "avg_wire_bytes": round(bytes_total / max(1, completed), 1),
        "statuses": statuses,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Blue Quire HTTP concurrency & latency load test")
    parser.add_argument("--url", default="", help="Optional running server base URL (e.g. http://127.0.0.1:8080)")
    parser.add_argument("--slug", default="load-shop", help="Shop slug for public endpoint load")
    parser.add_argument("--requests", type=int, default=400, help="Requests per concurrency stage")
    args = parser.parse_args()

    results = []
    if args.url:
        results.append(run_stage(args.url, f"/api/public/shops/{args.slug}", {"Accept-Encoding": "br, gzip"}, 200, 16))
        results.append(run_stage(args.url, "/static/app.js", {"Accept-Encoding": "br, gzip"}, args.requests, 32))
        results.append(run_stage(args.url, "/api/health/ready", {}, args.requests, 32))
    else:
        with tempfile.TemporaryDirectory(prefix="bq-load-") as tmp:
            db_path = Path(tmp) / "load.sqlite3"
            storage = Path(tmp) / "private"
            with patch.multiple(
                config,
                DATABASE=db_path,
                STORAGE=storage,
                ENV="development",
                MAX_HTTP_WORKERS=32,
                TRUSTED_PROXY_CIDRS="127.0.0.1/32",
            ):
                migrate(db_path)
                with closing(connect(db_path)) as conn:
                    sid, uid = setup_shop(conn, "Load Test Copy", args.slug, "load@example.test", "synthetic-load-pass-123")
                    pricing = dict(DEFAULT_SETTINGS["pricing"])
                    pricing["rates"] = {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125, "color_simplex_per_side": 800, "color_duplex_per_sheet": 500}}
                    save_setting(conn, sid, "pricing", pricing, uid, tuple(DEFAULT_SETTINGS))
                app = server_app.Application()
                server_app.application = app
                srv = server_app.BoundedHTTPServer(("127.0.0.1", 0), server_app.RequestHandler)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                try:
                    for conc in (8, 16, 32):
                        results.append(run_stage(
                            base, f"/api/public/shops/{args.slug}", {"Accept-Encoding": "br, gzip"},
                            args.requests, conc, distinct_client_ips=True,
                        ))
                    results.append(run_stage(base, "/static/app.js", {"Accept-Encoding": "br, gzip"}, args.requests, 32))
                    results.append(run_stage(base, "/api/health/ready", {}, args.requests, 32))
                    # Verify rate limiter blocks single abusive IP burst (>300 req/min) cleanly with HTTP 429
                    rl_stage = run_stage(
                        base, f"/api/public/shops/{args.slug}", {"Accept-Encoding": "br, gzip", "X-Forwarded-For": "198.51.100.250"},
                        400, 8, expect_rate_limit=True,
                    )
                    assert rl_stage["statuses"].get(429, 0) > 0, f"Expected rate-limit 429s in single-IP burst: {rl_stage}"
                    results.append(rl_stage)
                finally:
                    srv.shutdown()
                    srv.server_close()

    print(json.dumps(results, indent=2))
    failures = [r for r in results if r["errors"] > 0]
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
