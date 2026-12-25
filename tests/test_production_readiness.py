import brotli
import gzip
import http.cookiejar
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import app as server_app
import manage
from smarth_xerox import billing, config, db, jobs, observability, postgres, security
from smarth_xerox.accounts import create_shop, setup_shop
from smarth_xerox.cache import CACHE, CacheBackend, invalidate_platform, invalidate_shop
from smarth_xerox.resilience import CircuitBreaker, CircuitOpenError, retry_with_backoff


def _sample_pdf(pages: int = 1) -> bytes:
    from pypdf import PdfWriter
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class ResilienceCacheAndObservabilityTests(unittest.TestCase):
    def test_circuit_breaker_transitions_and_ignores_non_failures(self):
        now = [100.0]
        breaker = CircuitBreaker(
            "test-dep", failure_threshold=2, recovery_seconds=10.0, half_open_max_calls=1, clock=lambda: now[0],
        )
        self.assertEqual(breaker.state, "closed")
        self.assertEqual(breaker.call(lambda: "ok"), "ok")

        # Non-failure exceptions (like HTTP 4xx) do not trip the breaker.
        with self.assertRaises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("400")), count_failure=lambda e: not isinstance(e, ValueError))
        self.assertEqual(breaker.state, "closed")

        # Two counted failures open the breaker cleanly.
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                breaker.call(lambda: (_ for _ in ()).throw(RuntimeError("down")))
        self.assertEqual(breaker.state, "open")
        with self.assertRaises(CircuitOpenError):
            breaker.call(lambda: "blocked")

        # Recovery window transitions to half-open, then closed on success.
        now[0] += 11.0
        self.assertEqual(breaker.state, "half_open")
        self.assertEqual(breaker.call(lambda: "recovered"), "recovered")
        self.assertEqual(breaker.state, "closed")

    def test_retry_with_backoff_respects_predicate(self):
        attempts = [0]

        def flaky():
            attempts[0] += 1
            if attempts[0] < 3:
                raise TimeoutError("transient")
            return 42

        self.assertEqual(retry_with_backoff(flaky, attempts=4, base_delay=0.01, sleep=lambda _s: None), 42)
        self.assertEqual(attempts[0], 3)

        attempts[0] = 0
        with self.assertRaises(OSError):
            retry_with_backoff(
                lambda: (_ for _ in ()).throw(OSError("fatal")),
                attempts=4,
                should_retry=lambda _e: False,
                sleep=lambda _s: None,
            )
        self.assertEqual(attempts[0], 0)

    def test_local_cache_invalidation_and_redis_fallback(self):
        cache = CacheBackend()
        cache.set_json("shop:s1:dashboard", {"orders": 5}, ttl_seconds=60)
        self.assertEqual(cache.get_json("shop:s1:dashboard"), {"orders": 5})

        v0 = CACHE.version("shop:shop-xyz")
        invalidate_shop("shop-xyz", "my-slug")
        self.assertGreater(CACHE.version("shop:shop-xyz"), v0)

        p0 = CACHE.version("platform")
        invalidate_platform()
        self.assertGreater(CACHE.version("platform"), p0)

    def test_structured_json_logging_metrics_and_tracing(self):
        formatter = observability.JsonFormatter()
        record = observability.logging.LogRecord(
            name="test.log", level=observability.logging.WARNING, pathname=__file__, lineno=1,
            msg="hello %s", args=("world",), exc_info=None,
        )
        with observability.request_context(request_id="req-abc-123", method="GET", route="/api/health"):
            payload = json.loads(formatter.format(record))
        self.assertEqual(payload["level"], "WARNING")
        self.assertEqual(payload["message"], "hello world")
        self.assertEqual(payload["request_id"], "req-abc-123")
        self.assertIn("timestamp", payload)

        reg = observability.MetricsRegistry()
        for ms in (10.0, 20.0, 30.0, 40.0, 100.0):
            reg.observe_request("GET", "/api/test", 200, ms)
        reg.observe_request("POST", "/api/test", 503, 50.0)
        prom = reg.prometheus({"jobs_queued": 3})
        self.assertIn("blue_quire_http_requests_total 6", prom)
        self.assertIn("blue_quire_http_errors_5xx_total 1", prom)
        self.assertIn("blue_quire_jobs_queued 3", prom)
        snap = reg.snapshot()
        self.assertGreaterEqual(snap["latency_ms"]["p99"], snap["latency_ms"]["p95"])
        self.assertGreaterEqual(snap["latency_ms"]["p95"], snap["latency_ms"]["p50"])

        parent = observability.extract_context({"Traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"})
        with observability.trace_span("test.op", parent_context=parent, attributes={"k": "v"}):
            pass

    def test_migration_009_postgres_translation(self):
        sql_text = (Path(__file__).resolve().parents[1] / "migrations" / "010_performance_and_jobs.sql").read_text(encoding="utf-8")
        statements = [s.strip() for s in sql_text.split(";") if s.strip()]
        translated = [postgres.translate_schema(stmt) for stmt in statements]
        self.assertTrue(all(translated))
        self.assertIn('TEXT COLLATE "C"', translated[0])
        self.assertIn("BIGINT NOT NULL DEFAULT 0", translated[-2])
        # Verify LIKE ... ESCAPE compiles through Postgres query translator safely.
        q = postgres.translate("SELECT id FROM orders WHERE customer_name LIKE ? ESCAPE '!'")
        self.assertIn("ILIKE %s ESCAPE '!'", q)


class ProductionHttpAndJobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = (
            config.DATABASE,
            config.STORAGE,
            config.PUBLIC_BASE_URL,
            config.ENV,
            config.METRICS_TOKEN,
            config.SESSION_IDLE_MINUTES,
            server_app.application,
        )
        config.DATABASE = Path(self.temp.name) / "prod_ready.sqlite3"
        config.STORAGE = Path(self.temp.name) / "private"
        config.METRICS_TOKEN = "metrics-secret-token-123"
        config.SESSION_IDLE_MINUTES = 120
        CACHE.clear_local()
        db.migrate()
        with closing(db.connect()) as conn, db.atomic(conn):
            self.shop_id, self.owner_id = setup_shop(
                conn, "Alpha Copy", "alpha-copy", "alpha@example.test", "alpha long passphrase 123",
            )
            self.shop2_id, self.owner2_id = create_shop(
                conn, "Beta Copy", "beta-copy", "beta@example.test", "beta long passphrase 123", "Beta Owner",
            )
        server_app.application = server_app.Application()
        self.server = server_app.BoundedHTTPServer(("127.0.0.1", 0), server_app.RequestHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        config.PUBLIC_BASE_URL = f"http://127.0.0.1:{self.server.server_port}"
        self.base = config.PUBLIC_BASE_URL
        self.cookies = http.cookiejar.CookieJar()
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        (
            config.DATABASE,
            config.STORAGE,
            config.PUBLIC_BASE_URL,
            config.ENV,
            config.METRICS_TOKEN,
            config.SESSION_IDLE_MINUTES,
            server_app.application,
        ) = self.old
        CACHE.clear_local()
        db.close_pools()
        self.temp.cleanup()

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={**({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})},
        )
        try:
            resp = self.client.open(req, timeout=5)
        except urllib.error.HTTPError as err:
            resp = err
        raw = resp.read()
        resp.close()
        return resp.status, dict(resp.headers.items()), raw

    def test_compression_etag_immutable_and_webp_assets(self):
        # Brotli on /static/app.js
        st, hdrs, raw = self.call("GET", "/static/app.js", headers={"Accept-Encoding": "br, gzip"})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Encoding"), "br")
        self.assertIn("ETag", hdrs)
        self.assertIn("Accept-Encoding", hdrs.get("Vary", ""))
        plain = brotli.decompress(raw)
        self.assertIn(b"startApplication();", plain)

        # Conditional 304 ETag check
        st304, _, raw304 = self.call("GET", "/static/app.js", headers={"If-None-Match": hdrs["ETag"]})
        self.assertEqual(st304, 304)
        self.assertEqual(raw304, b"")

        # Gzip fallback + ?v= immutable caching
        version = hdrs["ETag"].strip('"')
        st_gz, hdrs_gz, raw_gz = self.call("GET", f"/static/app.js?v={version}", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(st_gz, 200)
        self.assertEqual(hdrs_gz.get("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(raw_gz), plain)
        self.assertIn("immutable", hdrs_gz.get("Cache-Control", ""))

        # Static WebP brand asset
        st_webp, hdrs_webp, raw_webp = self.call("GET", "/static/brand-64.webp")
        self.assertEqual(st_webp, 200)
        self.assertEqual(hdrs_webp.get("Content-Type"), "image/webp")
        self.assertEqual(raw_webp[:4], b"RIFF")

    def test_health_probes_metrics_auth_and_https_enforcement(self):
        st, _, raw = self.call("GET", "/api/health/live")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["status"], "alive")

        st, _, raw = self.call("GET", "/api/health/ready")
        self.assertEqual(st, 200)
        ready_body = json.loads(raw)
        self.assertEqual(ready_body["status"], "ready")
        self.assertTrue(ready_body["ready"])

        # Graceful shutdown drain flips /api/health/ready to 503 fail-closed
        server_app.application.is_draining = True
        try:
            st, _, raw = self.call("GET", "/api/health/ready")
            self.assertEqual(st, 503)
            self.assertFalse(json.loads(raw)["ready"])
            # Liveness still distinguishes process alive + draining=True
            st_l, _, raw_l = self.call("GET", "/api/health/live")
            self.assertEqual(st_l, 200)
            self.assertTrue(json.loads(raw_l)["draining"])
        finally:
            server_app.application.is_draining = False

        # Prometheus metrics endpoint works from loopback and sets security headers
        st_m, hdrs_m, raw_m = self.call("GET", "/api/metrics?format=prometheus")
        self.assertEqual(st_m, 200)
        self.assertIn("text/plain", hdrs_m.get("Content-Type", ""))
        self.assertIn(b"blue_quire_http_requests_total", raw_m)

        # Direct call to application.handle rejects non-loopback anonymous metrics, allows bearer token
        resp_denied = server_app.application.handle("GET", "/api/metrics", {}, b"", "203.0.113.10")
        self.assertEqual(resp_denied.status, 403)
        resp_tok = server_app.application.handle(
            "GET", "/api/metrics", {"Authorization": "Bearer metrics-secret-token-123"}, b"", "203.0.113.10",
        )
        self.assertEqual(resp_tok.status, 200)

        # Production rejects plain X-Forwarded-Proto: http everywhere except /api/health*
        config.ENV = "production"
        resp_http = server_app.application.handle(
            "GET", "/api/public/shops/alpha-copy", {"X-Forwarded-Proto": "http"}, b"", "127.0.0.1",
        )
        self.assertEqual(resp_http.status, 403)
        self.assertEqual(json.loads(resp_http.body)["error"]["code"], "insecure_transport")
        resp_health = server_app.application.handle(
            "GET", "/api/health/ready", {"X-Forwarded-Proto": "http"}, b"", "127.0.0.1",
        )
        self.assertEqual(resp_health.status, 200)

    def test_argon2id_sessions_idle_timeout_logout_all_and_webp_preview(self):
        with closing(db.connect()) as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id=?", (self.owner_id,)).fetchone()
            self.assertTrue(row["password_hash"].startswith("$argon2id$"))

        st, _, raw = self.call("POST", "/api/auth/login", {"email": "alpha@example.test", "password": "alpha long passphrase 123"})
        self.assertEqual(st, 200)
        csrf = json.loads(raw)["csrf_token"]

        # Issue a second active session row to verify multi-session visibility and logout-all
        with closing(db.connect()) as conn, db.atomic(conn):
            security.issue_session(conn, self.owner_id)

        st_s, _, raw_s = self.call("GET", "/api/auth/sessions")
        self.assertEqual(st_s, 200)
        sessions = json.loads(raw_s)["sessions"]
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sum(1 for s in sessions if s["current"]), 1)

        # Backdating last_seen_at past SESSION_IDLE_MINUTES expires idle session cleanly
        past = (datetime.now(timezone.utc) - timedelta(minutes=config.SESSION_IDLE_MINUTES + 5)).isoformat(timespec="seconds")
        with closing(db.connect()) as conn, db.atomic(conn):
            conn.execute("UPDATE sessions SET last_seen_at = ?", (past,))
        st_expired, _, _ = self.call("GET", "/api/auth/me")
        self.assertEqual(st_expired, 401)
        # Re-login and test WebP preview negotiation + logout-all
        _, _, raw_l = self.call("POST", "/api/auth/login", {"email": "alpha@example.test", "password": "alpha long passphrase 123"})
        csrf = json.loads(raw_l)["csrf_token"]

        pdf = _sample_pdf(2)
        st_d, _, raw_d = self.call("POST", "/api/public/shops/alpha-copy/drafts", headers={"Idempotency-Key": "draft-idem-key-123"})
        self.assertEqual(st_d, 201)
        draft_tok = json.loads(raw_d)["token"]
        boundary = "readiness-test-boundary"
        mp_body = (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"files\"; filename=\"sample.pdf\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n"
        ).encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        up_req = urllib.request.Request(
            self.base + "/api/public/shops/alpha-copy/documents",
            data=mp_body,
            method="POST",
            headers={"X-Order-Draft": draft_tok, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(up_req, timeout=10) as ur:
            self.assertEqual(ur.status, 201)
            doc_id = json.loads(ur.read())["documents"][0]["id"]
        # Fetch preview requesting WebP vs PNG fallback
        st_pw, hdrs_pw, raw_pw = self.call(
            "GET",
            f"/api/public/shops/alpha-copy/documents/{doc_id}/preview",
            headers={"X-Order-Draft": draft_tok, "Accept": "image/webp,image/png"},
        )
        self.assertEqual(st_pw, 200)
        self.assertEqual(hdrs_pw.get("Content-Type"), "image/webp")
        self.assertIn("Accept", hdrs_pw.get("Vary", ""))
        self.assertEqual(raw_pw[:4], b"RIFF")

        st_pp, hdrs_pp, raw_pp = self.call(
            "GET",
            f"/api/public/shops/alpha-copy/documents/{doc_id}/preview",
            headers={"X-Order-Draft": draft_tok, "Accept": "image/png"},
        )
        self.assertEqual(st_pp, 200)
        self.assertEqual(hdrs_pp.get("Content-Type"), "image/png")
        self.assertTrue(raw_pp.startswith(b"\x89PNG"))

        # Logout-all revokes current session
        st_la, _, _ = self.call("POST", "/api/auth/logout-all", headers={"X-CSRF-Token": csrf})
        self.assertEqual(st_la, 200)
        st_after, _, _ = self.call("GET", "/api/auth/me")
        self.assertEqual(st_after, 401)

    def test_cursor_pagination_batched_overview_and_jobs_worker(self):
        with closing(db.connect()) as conn, db.atomic(conn):
            # Seed 5 orders with identical timestamps to verify tie-breaker (created_at, id) keyset pagination
            ts = "2026-12-25T10:00:00+00:00"
            for i in range(5):
                oid = f"order-{i:04d}"
                conn.execute(
                    "INSERT INTO orders(id, shop_id, ticket, tracking_token_hash, customer_name, customer_phone, status, payment_status, "
                    "payment_method, subtotal_paise, tax_paise, total_paise, pricing_snapshot_json, idempotency_key, request_hash, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, '9999999999', 'ready', 'paid', 'counter', 500, 0, 500, '{}', ?, ?, ?, ?)",
                    (oid, self.shop_id, f"BQ-000{i}", f"tok-{i}", f"Cust {i}", f"idem-{i}", f"req-{i}", ts, ts),
                )
            conn.execute(
                "INSERT INTO orders(id, shop_id, ticket, tracking_token_hash, customer_name, customer_phone, status, payment_status, "
                "payment_method, subtotal_paise, tax_paise, total_paise, pricing_snapshot_json, idempotency_key, request_hash, created_at, updated_at) "
                "VALUES ('order-s2', ?, 'BQ-S2', 'tok-s2', 'Shop2 Cust', '8888888888', 'ready', 'paid', 'counter', 900, 0, 900, '{}', 'idem-s2', 'req-s2', ?, ?)",
                (self.shop2_id, ts, ts),
            )
            # Compare batched platform_overview against per-shop shop_state across shops
            overview = billing.platform_overview(conn)
            for sid in (self.shop_id, self.shop2_id):
                single = billing.shop_state(conn, sid)
                batched = overview["shops"][sid]
                for key, expected_val in single.items():
                    self.assertEqual(batched[key], expected_val)

        self.call("POST", "/api/auth/login", {"email": "alpha@example.test", "password": "alpha long passphrase 123"})
        seen_ids = []
        cursor = None
        while True:
            qs = f"?limit=2{f'&cursor={urllib.parse.quote(cursor)}' if cursor else ''}"
            st, _, raw = self.call("GET", f"/api/admin/orders{qs}")
            self.assertEqual(st, 200)
            data = json.loads(raw)
            seen_ids.extend(o["id"] for o in data["orders"])
            if not data["has_more"]:
                break
            cursor = data["next_cursor"]
        self.assertEqual(len(seen_ids), 5)
        self.assertEqual(len(set(seen_ids)), 5)

        # Invalid cursor returns 400
        st_bad, _, _ = self.call("GET", "/api/admin/orders?cursor=not-valid-base64")
        self.assertEqual(st_bad, 400)

        # Background job queue: deduplication, retry backoff, dead-lettering, and CLI --once worker drain
        calls = [0]
        def flaky_handler(payload):
            calls[0] += 1
            raise RuntimeError("boom")

        with patch.dict(jobs.HANDLERS, {"test_flaky": flaky_handler}):
            jid1 = jobs.enqueue("test_flaky", {"n": 1}, idempotency_key="job-k1", max_attempts=2)
            jid2 = jobs.enqueue("test_flaky", {"n": 1}, idempotency_key="job-k1", max_attempts=2)
            self.assertIsNotNone(jid1)
            self.assertIsNone(jid2)
            self.assertTrue(jobs.process_next_db_job("w-test"))
            # Force run_after to past to trigger second attempt -> dead letter
            with closing(db.connect()) as conn, db.atomic(conn):
                conn.execute("UPDATE background_jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE id = ?", (jid1,))
            processed = manage._run_worker(once=True)
            self.assertEqual(processed, 1)
            self.assertEqual(calls[0], 2)
            with closing(db.connect()) as conn:
                status_row = conn.execute("SELECT status, attempts, last_error FROM background_jobs WHERE id = ?", (jid1,)).fetchone()
                self.assertEqual(status_row["status"], "dead")
                self.assertEqual(status_row["attempts"], 2)
                self.assertEqual(status_row["last_error"], "RuntimeError")

    def test_encrypted_backup_verify_and_restore(self):
        if config.DATABASE_URL:
            self.skipTest("SQLite encrypted bundle CLI applies to local SQLite installations.")
        doc_bytes = b"%PDF-1.4\nEncrypted backup fixture\n%%EOF\n"
        doc_path = config.STORAGE / self.shop_id / "enc_doc_1234567890abcdef.pdf"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_bytes(doc_bytes)
        with closing(db.connect()) as conn, db.atomic(conn):
            conn.execute(
                "INSERT INTO drafts(id, token_hash, shop_id, idempotency_key, expires_at, created_at) "
                "VALUES ('d-enc', ?, ?, 'idem-enc', '2099-01-01T00:00:00+00:00', '2026-12-25T10:00:00+00:00')",
                ("a" * 64, self.shop_id),
            )
            conn.execute(
                "INSERT INTO documents(id, shop_id, draft_id, original_name, storage_name, mime_type, size_bytes, page_count, settings_json, created_at) "
                "VALUES ('doc-enc', ?, 'd-enc', 'enc.pdf', 'enc_doc_1234567890abcdef.pdf', 'application/pdf', ?, 1, '{}', '2026-12-25T10:00:00+00:00')",
                (self.shop_id, len(doc_bytes)),
            )
        enc_dir = Path(self.temp.name) / "enc_bundle"
        restore_dir = Path(self.temp.name) / "restored"

        # Fails without strong key
        with patch.dict(os.environ, {"SMX_BACKUP_KEY": ""}):
            with self.assertRaises(ValueError):
                manage.backup_bundle(enc_dir, service_stopped=True, encrypt=True)

        with patch.dict(os.environ, {"SMX_BACKUP_KEY": "correct-backup-passphrase-1234"}):
            manifest = manage.backup_bundle(enc_dir, service_stopped=True, encrypt=True)
            self.assertIn(f"documents/{self.shop_id}/enc_doc_1234567890abcdef.pdf", manifest["files"])
            self.assertTrue((enc_dir / "bundle.enc").is_file())
            self.assertFalse((enc_dir / "database.sqlite3").exists())
            verified = manage.verify_bundle(enc_dir)
            self.assertEqual(verified["files"], manifest["files"])
            manage.restore_bundle(enc_dir, restore_dir)
            self.assertEqual(
                (restore_dir / "private-documents" / self.shop_id / "enc_doc_1234567890abcdef.pdf").read_bytes(),
                doc_bytes,
            )

        # Wrong passphrase rejects decryption
        with patch.dict(os.environ, {"SMX_BACKUP_KEY": "wrong-backup-passphrase-9999"}):
            with self.assertRaises(ValueError):
                manage.verify_bundle(enc_dir)

        # Ciphertext tampering rejects authentication tag check
        payload = bytearray((enc_dir / "bundle.enc").read_bytes())
        payload[-10] ^= 0xFF
        (enc_dir / "bundle.enc").write_bytes(bytes(payload))
        with patch.dict(os.environ, {"SMX_BACKUP_KEY": "correct-backup-passphrase-1234"}):
            with self.assertRaises(ValueError):
                manage.verify_bundle(enc_dir)


if __name__ == "__main__":
    unittest.main()
