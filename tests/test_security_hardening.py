"""Regression coverage for production request, authentication and reporting boundaries."""
import hashlib
import json
import socket
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

import app as server_app
from smarth_xerox import config
from smarth_xerox.accounts import create_shop, setup_shop
from smarth_xerox.db import connect, migrate
from smarth_xerox.http_app import Application, LOGIN_ACCOUNT_LIMIT
from smarth_xerox.security import RateLimiter, digest, random_token


PASSWORD = "a unique long shop passphrase"
NEW_PASSWORD = "another unique long passphrase"
OWNER = "owner@example.test"
PUBLIC = "/api/public/shops/north"


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = patch.multiple(
            config, DATABASE=Path(self.temp.name) / "test.sqlite3",
            STORAGE=Path(self.temp.name) / "private", ENV="development",
            PUBLIC_BASE_URL="http://127.0.0.1:8080", SECURE_COOKIES=False,
            RAZORPAY_KEY_ID="", RAZORPAY_KEY_SECRET="", RAZORPAY_WEBHOOK_SECRET="",
            RAZORPAY_MERCHANT_SHOP_SLUG="", RAZORPAY_MERCHANT_APPROVED=False,
        )
        self.config.start()
        self.addCleanup(self.config.stop)
        migrate()
        conn = connect()
        try:
            self.shop, self.owner = setup_shop(conn, "North Copy", "north", OWNER, PASSWORD)
            self.other_shop, self.other_owner = create_shop(
                conn, "South Copy", "south", "south@example.test", PASSWORD, "South Owner",
            )
        finally:
            conn.close()
        self.app = Application()

    def call(self, method, path, data=None, headers=None, remote="198.51.100.10", raw=None):
        response = self.app.handle(method, path, headers or {},
                                   raw if raw is not None else (json.dumps(data).encode() if data is not None else b""),
                                   remote)
        return response, json.loads(response.body) if response.content_type.startswith("application/json") else response.body

    def login(self, email=OWNER, password=PASSWORD):
        response, result = self.call("POST", "/api/auth/login", {"email": email, "password": password})
        self.assertEqual(response.status, 200, result)
        cookies = response.headers["Set-Cookie"]
        return {"Cookie": "; ".join(item.split(";", 1)[0] for item in cookies),
                "X-CSRF-Token": result["csrf_token"], "X-Shop-Slug": "north"}

    def staff(self, owner, email, permissions):
        response, result = self.call("POST", "/api/admin/staff", {
            "name": email, "email": email, "password": PASSWORD, "permissions": permissions,
        }, owner)
        self.assertEqual(response.status, 201, result)
        return result["staff"]["id"]

    def test_dashboard_financial_totals_require_report_permission(self):
        owner = self.login()
        staff = "counter@example.test"
        self.staff(owner, staff, {"orders.view": True})
        worker = self.login(staff)
        status, result = self.call("GET", "/api/admin/dashboard", headers=worker)
        self.assertEqual(status.status, 200, result)
        d = result["dashboard"]
        self.assertIn("order_status_counts", d)
        self.assertIn("printed", d)
        self.assertNotIn("today_revenue_paise", d)
        self.assertNotIn("pending_amount_paise", d)
        _, allowed = self.call("GET", "/api/admin/dashboard", headers=owner)
        self.assertIn("today_revenue_paise", allowed["dashboard"])
        response, _ = self.call("GET", "/api/admin/dashboard", headers={**worker, "X-Shop-Slug": "south"})
        self.assertEqual(response.status, 403)

    def test_production_origin_and_fetch_metadata(self):
        with patch.multiple(config, ENV="production", PUBLIC_BASE_URL="https://copera.example.test", SECURE_COOKIES=True):
            payload = {"email": OWNER, "password": PASSWORD}
            for origin in ("http://copera.example.test", "https://evil.example.test", "null",
                           "https://copera.example.test:444", "https://copera.example.test@evil.example.test"):
                response, _ = self.call("POST", "/api/auth/login", payload,
                                        {"Host": "copera.example.test", "Origin": origin})
                self.assertEqual(response.status, 403, origin)
            response, _ = self.call("POST", "/api/auth/login", payload, {"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(response.status, 403)
            response, result = self.call("POST", "/api/auth/login", payload,
                                         {"Host": "copera.example.test", "Origin": "https://copera.example.test:443"})
            self.assertEqual(response.status, 200, result)
            for cookie in response.headers["Set-Cookie"]:
                self.assertIn("; Secure", cookie)
                self.assertIn("SameSite=Lax", cookie)
            self.assertIn("HttpOnly", response.headers["Set-Cookie"][0])

    def test_session_rotation_csrf_password_change_and_relogin(self):
        old = self.login()
        new_session = self.login()
        self.assertEqual(self.call("GET", "/api/auth/me", headers=old)[0].status, 401)
        request = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        self.assertEqual(self.call("POST", "/api/auth/change-password", request,
                                   {**new_session, "X-CSRF-Token": "wrong"})[0].status, 403)
        self.assertEqual(self.call("POST", "/api/auth/change-password", request,
                                   {**new_session, "Cookie": new_session["Cookie"].split(";")[0]})[0].status, 403)
        wrong = {**request, "current_password": "deliberately wrong password"}
        self.assertEqual(self.call("POST", "/api/auth/change-password", wrong, new_session)[0].status, 401)
        response, result = self.call("POST", "/api/auth/change-password", request, new_session)
        self.assertEqual(response.status, 200, result)
        self.assertTrue(result["signed_out"])
        self.assertTrue(all("Max-Age=0" in cookie for cookie in response.headers["Set-Cookie"]))
        self.assertEqual(self.call("GET", "/api/auth/me", headers=new_session)[0].status, 401)
        self.assertEqual(self.call("POST", "/api/auth/login", {"email": OWNER, "password": PASSWORD})[0].status, 401)
        session = self.login(password=NEW_PASSWORD)
        self.assertEqual(self.call("GET", "/api/auth/me", headers=session)[0].status, 200)

    def test_legacy_scrypt_upgrades_on_verified_login(self):
        salt = bytes.fromhex("01" * 16)
        for n, p in ((16384, 1), (32768, 3)):
            with self.subTest(n=n):
                self.check_upgrade(f"scrypt${n}$8${p}$" + salt.hex() + "$" + hashlib.scrypt(
                    PASSWORD.encode(), salt=salt, n=n, r=8, p=p, dklen=64, maxmem=64 * 1024 * 1024).hex())

    def check_upgrade(self, legacy):
        conn = connect()
        try:
            conn.execute("UPDATE users SET password_hash=? WHERE id=?", (legacy, self.owner))
            self.assertEqual(self.call("POST", "/api/auth/login", {
                "email": OWNER, "password": "wrong long password always",
            })[0].status, 401)
            self.assertEqual(conn.execute("SELECT password_hash FROM users WHERE id=?", (self.owner,)).fetchone()[0], legacy)
            self.login()
            upgraded = conn.execute("SELECT password_hash FROM users WHERE id=?", (self.owner,)).fetchone()[0]
            self.assertTrue(upgraded.startswith("$argon2id$v=19$m=47104,t=2,p=1$"))
            self.assertNotEqual(upgraded, legacy)
        finally:
            conn.close()
        self.login()

    def test_account_limit_cross_ip_case_insensitive(self):
        for index in range(LOGIN_ACCOUNT_LIMIT):
            response, _ = self.call("POST", "/api/auth/login", {"email": "  OWNER@EXAMPLE.TEST ", "password": "not the real password"},
                                    remote=f"198.51.100.{index + 1}")
            self.assertEqual(response.status, 401)
        response, _ = self.call("POST", "/api/auth/login", {"email": OWNER, "password": PASSWORD}, remote="203.0.113.1")
        self.assertEqual(response.status, 429)
        self.assertGreater(int(response.headers["Retry-After"]), 0)

    def test_atomic_rate_limit_and_bounded_live_state(self):
        limiter = RateLimiter(max_keys=2, clock=lambda: 1000.0)
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(lambda _: limiter.reserve([("login", "account", 5, 60)]), range(30)))
        self.assertEqual(results.count(0), 5)
        self.assertEqual(limiter.reserve([("login", "second", 5, 60)]), 0)
        self.assertEqual(limiter.reserve([("login", "third", 5, 60)]), 60)
        self.assertEqual(limiter.reserve([("login", "account", 5, 60)]), 60)

    def test_staff_cannot_escalate_or_manage_higher_privileged_peer(self):
        owner = self.login()
        manager_id = self.staff(owner, "manager@example.test", {"staff.manage": True})
        pricing_id = self.staff(owner, "pricing@example.test", {"prices.manage": True})
        manager = self.login("manager@example.test")
        self.assertEqual(self.call("PATCH", f"/api/admin/staff/{manager_id}",
                                   {"permissions": {"prices.manage": True}}, manager)[0].status, 403)
        self.assertEqual(self.call("PATCH", f"/api/admin/staff/{pricing_id}", {"enabled": False}, manager)[0].status, 403)
        self.assertEqual(self.call("POST", "/api/admin/staff", {
            "name": "Third", "email": "third@example.test", "password": PASSWORD,
            "permissions": {"payments.manage": True}
        }, manager)[0].status, 403)
        pricing = self.login("pricing@example.test")
        response, payload = self.call("GET", "/api/admin/settings", headers=pricing)
        self.assertEqual(response.status, 200, payload)
        self.assertEqual(set(payload["settings"]), {"general", "pricing"})
        self.assertEqual(set(payload["settings"]["general"]), {"enabled_paper_sizes", "enabled_add_ons"})
        self.assertEqual(self.call("GET", "/api/admin/settings", headers={**pricing, "X-Shop-Slug": "south"})[0].status, 403)
        self.assertEqual(self.call("PUT", "/api/admin/settings", {"key": "profile", "value": {"name": "changed"}}, pricing)[0].status, 403)
        self.assertEqual(self.call("PATCH", f"/api/admin/staff/{pricing_id}", {"enabled": False}, owner)[0].status, 200)
        self.assertEqual(self.call("GET", "/api/auth/me", headers=pricing)[0].status, 401)

    def test_suspended_agent_and_tenant_scoped_merchant_checkout(self):
        conn = connect()
        token = random_token()
        try:
            conn.execute("INSERT INTO print_agents(id,shop_id,name,token_hash,created_at) VALUES ('agent',?,?,?,?)",
                         (self.shop, "Test printer", digest(token), "2026-12-01T00:00:00+00:00"))
            conn.execute("UPDATE shops SET status='suspended' WHERE id=?", (self.shop,))
        finally:
            conn.close()
        headers = {"Authorization": f"Bearer {token}"}
        self.assertIn(self.call("GET", "/api/agent/me", headers=headers)[0].status, (401, 403))
        self.assertIn(self.call("GET", "/api/agent/jobs/any/state", headers=headers)[0].status, (401, 403))
        self.assertIn(self.call("POST", "/api/agent/heartbeat", {"printers": []}, headers)[0].status, (401, 403))
        with patch.multiple(config, ENV="production", PUBLIC_BASE_URL="https://copera.example.test", SECURE_COOKIES=True,
                            RAZORPAY_KEY_ID="rzp_test_fixture", RAZORPAY_KEY_SECRET="fixture-secret",
                            RAZORPAY_WEBHOOK_SECRET="fixture-webhook", RAZORPAY_MERCHANT_APPROVED=True,
                            RAZORPAY_MERCHANT_SHOP_SLUG="south"):
            config.validate_runtime()
            self.assertTrue(config.online_checkout_allowed("south"))
            self.assertFalse(config.online_checkout_allowed("north"))
            conn = connect()
            try:
                conn.execute("UPDATE shops SET status='active' WHERE id=?", (self.shop,))
            finally:
                conn.close()
            self.assertFalse(self.call("GET", PUBLIC)[1]["shop"]["online_payment_available"])
            self.assertTrue(self.call("GET", "/api/public/shops/south")[1]["shop"]["online_payment_available"])
            self.assertEqual(self.call("POST", PUBLIC + "/orders/payment", {"order_id": "not-a-real-order"})[0].status, 409)
            with patch.object(config, "RAZORPAY_MERCHANT_APPROVED", False):
                with self.assertRaises(ValueError):
                    config.validate_runtime()
                self.assertFalse(config.online_checkout_allowed("south"))

    def test_production_word_uploads_never_advertised_or_enabled(self):
        session = self.login()
        conn = connect()
        try:
            row = conn.execute("SELECT value_json FROM shop_settings WHERE shop_id=? AND setting_key='general'",
                               (self.shop,)).fetchone()
            settings = json.loads(row[0])
            settings["formats"] += ["doc", "docx"]
            conn.execute("UPDATE shop_settings SET value_json=? WHERE shop_id=? AND setting_key='general'",
                         (json.dumps(settings), self.shop))
        finally:
            conn.close()
        with patch.object(config, "ENV", "production"):
            self.assertEqual(set(self.call("GET", PUBLIC)[1]["shop"]["formats"]), {"pdf", "jpg", "jpeg", "png"})
            self.assertEqual(set(self.call("GET", "/api/admin/settings", headers=session)[1]["settings"]["general"]["formats"]),
                             {"pdf", "jpg", "jpeg", "png"})
            response, result = self.call("PUT", "/api/admin/settings", {"key": "general", "value": {
                "formats": ["pdf", "docx"]
            }}, session)
            self.assertEqual(response.status, 422, result)

    def test_exact_expired_and_pruned_order_replay(self):
        owner = self.login()
        response, result = self.call("PUT", "/api/admin/settings", {"key": "pricing", "value": {
            "rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125,
                             "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}}
        }}, owner)
        self.assertEqual(response.status, 200, result)
        response, result = self.call("POST", PUBLIC + "/drafts", headers={"Idempotency-Key": "draft-key-test"})
        self.assertEqual(response.status, 201, result)
        token, draft_id = result["token"], result["draft"]["id"]
        boundary = "----security-regression"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"notes.pdf\"\r\n"
                "Content-Type: application/pdf\r\n\r\n").encode() + b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF" + f"\r\n--{boundary}--\r\n".encode()
        draft_headers = {"X-Order-Draft": token}
        response, upload = self.call("POST", PUBLIC + "/documents", headers={
            **draft_headers, "Content-Type": f"multipart/form-data; boundary={boundary}"
        }, raw=body)
        self.assertEqual(response.status, 201, upload)
        restored, before_checkout = self.call("GET", PUBLIC + "/documents", headers=draft_headers)
        self.assertEqual(restored.status, 200, before_checkout)
        self.assertEqual(len(before_checkout["documents"]), 1)
        self.assertNotIn("recovered_order", before_checkout)
        response, quote = self.call("POST", PUBLIC + "/quote", headers=draft_headers)
        self.assertEqual(response.status, 200, quote)
        request = {"customer_name": "Sample", "customer_phone": "9876543210", "payment_method": "counter",
                   "accepted_total_paise": quote["quote"]["total_paise"], "quote_revision": quote["quote"]["quote_revision"]}
        order_headers = {**draft_headers, "Idempotency-Key": "exact-order-replay"}
        response, created = self.call("POST", PUBLIC + "/orders", request, order_headers)
        self.assertEqual(response.status, 201, created)
        def assert_recovery():
            response, recovered = self.call("GET", PUBLIC + "/documents", headers=draft_headers)
            self.assertEqual(response.status, 200, recovered)
            self.assertEqual(set(recovered), {"documents", "recovered_order"})
            self.assertEqual(recovered["documents"], [])
            self.assertEqual(recovered["recovered_order"]["id"], created["order"]["id"])
            track, tracked = self.call("GET", PUBLIC + "/orders/" + created["order"]["ticket"],
                                       headers={"X-Tracking-Token": token})
            self.assertEqual(track.status, 200, tracked)
            self.assertEqual(recovered["recovered_order"], tracked["order"])
            self.assertNotIn("tracking_token", recovered)
            self.assertNotIn("customer_phone", recovered["recovered_order"])
            self.assertEqual(self.call("GET", "/api/public/shops/south/documents", headers=draft_headers)[0].status, 404)
            self.assertEqual(self.call("GET", PUBLIC + "/documents", headers={"X-Order-Draft": random_token()})[0].status, 404)
        assert_recovery()
        conn = connect()
        try:
            conn.execute("UPDATE drafts SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (draft_id,))
            for remove in (False, True):
                if remove:
                    conn.execute("DELETE FROM drafts WHERE id=?", (draft_id,))
                assert_recovery()
                response, replay = self.call("POST", PUBLIC + "/orders", request, order_headers)
                self.assertEqual(response.status, 200, replay)
                self.assertEqual(replay["order"]["id"], created["order"]["id"])
                self.assertNotEqual(self.call("POST", PUBLIC + "/orders", request,
                                              {**order_headers, "Idempotency-Key": "new-order-nope"})[0].status, 201)
                self.assertNotEqual(self.call("POST", PUBLIC + "/orders", {**request, "customer_name": "Different"},
                                              order_headers)[0].status, 200)
            conn.execute("UPDATE shops SET status='suspended' WHERE id=?", (self.shop,))
            assert_recovery()
            self.assertEqual(conn.execute("SELECT count(*) FROM orders WHERE shop_id=?", (self.shop,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM payments WHERE shop_id=?", (self.shop,)).fetchone()[0], 1)
        finally:
            conn.close()

    def test_json_csv_and_ist_reporting(self):
        headers = self.login()
        self.assertEqual(self.call("POST", "/api/auth/login", raw=b'{"email":"x","password":NaN}')[0].status, 400)
        self.assertEqual(self.call("POST", "/api/auth/login", raw=b'{"email":"\\ud800","password":"x"}')[0].status, 400)
        self.assertEqual(Application._csv_safe(" =HYPERLINK(\"test\")"), "' =HYPERLINK(\"test\")")
        self.assertEqual(Application._csv_safe("+919123456789"), "'+919123456789")
        self.assertEqual(Application._csv_safe(200), 200)
        self.assertEqual(Application._date_filter({"from": ["2026-12-22"], "to": ["2026-12-22"]}),
                         ("2026-12-21T18:30:00+00:00", "2026-12-22T18:30:00+00:00"))
        self.assertEqual(self.call("GET", "/api/admin/orders?from=2026-02-31", headers=headers)[0].status, 400)
        conn = connect()
        try:
            created = "2026-12-19T12:00:00+00:00"
            conn.execute("INSERT INTO orders(id,shop_id,ticket,tracking_token_hash,payment_method,subtotal_paise,"
                         "tax_paise,total_paise,pricing_snapshot_json,idempotency_key,request_hash,created_at,updated_at) "
                         "VALUES ('sample',?,'TEST-001','fixture','counter',100,0,100,'{}','test-key','hash',?,?)",
                         (self.shop, created, created))
            conn.execute("UPDATE orders SET status='confirmed', payment_status='paid' WHERE id='sample'")
            for oid, amount, status in (("open", 125, "awaiting_payment"), ("closed", 300, "cancelled")):
                conn.execute("INSERT INTO orders(id,shop_id,ticket,tracking_token_hash,payment_method,subtotal_paise,"
                             "tax_paise,total_paise,pricing_snapshot_json,idempotency_key,request_hash,created_at,updated_at,status) "
                             "VALUES (?, ?, ?, ?, 'counter', ?, 0, ?, '{}', ?, 'hash', ?, ?, ?)",
                             (oid, self.shop, oid, oid, amount, amount, oid, created, created, status))
                conn.execute("INSERT INTO payments(id,shop_id,order_id,provider,amount_paise,status,idempotency_key,created_at,updated_at) "
                             "VALUES (?, ?, ?, 'counter', ?, 'pending', ?, ?, ?)",
                             ("p-" + oid, self.shop, oid, amount, oid, created, created))
            rows = [(f"p{index}", self.shop, "sample", "counter", 100, "paid", f"k{index}", created, created,
                     "2026-12-21T18:30:00+00:00" if index < 260 else None) for index in range(261)]
            conn.executemany("INSERT INTO payments(id,shop_id,order_id,provider,amount_paise,status,idempotency_key,created_at,"
                             "updated_at,paid_at) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            conn.executemany("INSERT INTO refunds(id,shop_id,payment_id,amount_paise,status,created_at,processed_at) "
                             "VALUES (?,?,?,?,?,?,?)",
                             [("done", self.shop, "p0", 40, "processed", created, "2026-12-22T18:29:59+00:00"),
                              ("pending", self.shop, "p1", 20, "processing", created, None)])
            totals = Application._payment_totals(conn, self.shop, date(2026, 12, 22))
            self.assertEqual(totals["gross_collected_paise"], 26100)
            self.assertEqual(totals["today_revenue_paise"], 26000)
            self.assertEqual(totals["unknown_paid_time_paise"], 100)
            self.assertEqual(totals["refunds_paise"], 40)
            self.assertEqual(totals["today_refunds_paise"], 40)
            self.assertEqual(totals["pending_refunds_paise"], 20)
            self.assertEqual(totals["pending_paise"], 125)
            self.assertEqual(totals["net_collected_paise"], 26060)
            self.assertEqual(totals["today_net_collected_paise"], 25960)
        finally:
            conn.close()
        response, result = self.call("GET", "/api/admin/payments", headers=headers)
        self.assertEqual(response.status, 200, result)
        self.assertEqual(len(result["payments"]), 250)
        self.assertEqual(result["totals"]["revenue_paise"], 26100)
        self.assertEqual(result["totals"]["pending_paise"], 125)

    def test_http_framing_and_forwarded_ip_trust(self):
        self.addCleanup(setattr, server_app, "application", server_app.application)
        server_app.application = self.app
        server = server_app.BoundedHTTPServer(("127.0.0.1", 0), server_app.RequestHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        def raw(request):
            with socket.create_connection(server.server_address, timeout=3) as sock:
                sock.sendall(request)
                sock.shutdown(socket.SHUT_WR)
                response = b""
                while chunk := sock.recv(4096):
                    response += chunk
                return response
        for malformed in (
            b"POST /api/auth/login HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
            b"POST /api/auth/login HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nHost: evil\r\n\r\n",
            b"POST /api/auth/login HTTP/1.1\r\nHost: localhost\r\nOrigin: http://localhost\r\nOrigin: http://evil\r\n\r\n",
        ):
            self.assertIn(b" 400 ", raw(malformed).split(b"\r\n", 1)[0])
        with patch.multiple(config, ENV="production", PUBLIC_BASE_URL="https://copera.example.test"):
            self.assertIn(b" 421 ", raw(b"GET / HTTP/1.1\r\nHost: evil.test\r\n\r\n").split(b"\r\n", 1)[0])
            with patch.object(config, "VERCEL", True):
                moved = raw(b"GET /?shop=demo HTTP/1.1\r\nHost: blue-quire-abc.vercel.app\r\n\r\n")
                self.assertIn(b" 307 ", moved.split(b"\r\n", 1)[0])
                self.assertIn(b"\r\nLocation: https://copera.example.test/?shop=demo\r\n", moved)
                for request in (b"GET /api/public/default-shop", b"POST /"):
                    refused = raw(request + b" HTTP/1.1\r\nHost: blue-quire-abc.vercel.app\r\n\r\n")
                    self.assertIn(b" 421 ", refused.split(b"\r\n", 1)[0])
                    self.assertNotIn(b"Location:", refused)
                same = raw(b"GET /?shop=demo HTTP/1.1\r\nHost: copera.example.test\r\n\r\n")
                self.assertIn(b" 200 ", same.split(b"\r\n", 1)[0])
            result = raw(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            self.assertIn(b" 200 ", result.split(b"\r\n", 1)[0])
            self.assertIn(b'"status":"ok"', result)
            self.assertIn(b"Cache-Control: no-store", result)
            self.assertIn(b"X-Content-Type-Options: nosniff", result)
        with patch.object(config, "TRUSTED_PROXY_CIDRS", "10.0.0.0/24"):
            self.assertEqual(server_app.request_client_ip("203.0.113.2", {"X-Forwarded-For": "1.1.1.1"}), "203.0.113.2")
            self.assertEqual(server_app.request_client_ip("10.0.0.2", {"X-Forwarded-For": "1.1.1.1, 198.51.100.4, 10.0.0.3"}), "198.51.100.4")


if __name__ == "__main__":
    unittest.main()
