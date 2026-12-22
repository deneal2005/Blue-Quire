import http.cookiejar
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from smarth_xerox import config
from smarth_xerox.accounts import create_shop, create_super_admin, setup_shop
from smarth_xerox.db import connect, migrate

import app as server_app


class HttpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = (config.DATABASE, config.STORAGE, config.PUBLIC_BASE_URL, server_app.application)
        config.DATABASE = Path(self.temp.name) / "test.sqlite3"
        config.STORAGE = Path(self.temp.name) / "private"
        migrate()
        conn = connect()
        with conn:
            self.shop_id, self.owner_id = setup_shop(
                conn, "North Copy", "north-copy", "owner@example.test", "a long and unique passphrase",
            )
            self.other_shop, self.other_owner = create_shop(
                conn, "South Copy", "south-copy", "south@example.test", "another long passphrase 123",
                "South owner",
            )
        conn.close()
        server_app.application = server_app.Application()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_app.RequestHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        config.PUBLIC_BASE_URL = f"http://127.0.0.1:{self.server.server_port}"
        self.base = config.PUBLIC_BASE_URL
        self.cookies = http.cookiejar.CookieJar()
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        _, login = self.call("POST", "/api/auth/login", {"email": "owner@example.test", "password": "a long and unique passphrase"})
        self.csrf = login["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        config.DATABASE, config.STORAGE, config.PUBLIC_BASE_URL, server_app.application = self.old
        self.temp.cleanup()

    def call(self, method, path, value=None, headers=None, raw=None, content_type="application/json"):
        data = raw if raw is not None else (json.dumps(value).encode() if value is not None else None)
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": content_type, **(headers or {})})
        try:
            response = self.client.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        body = response.read()
        if response.headers.get_content_type() == "application/json":
            return response.status, json.loads(body)
        return response.status, body

    def admin_headers(self):
        return {"X-CSRF-Token": self.csrf, "X-Shop-Slug": "north-copy"}

    def test_live_print_layout_quote_replacement_and_private_output(self):
        import io
        from pypdf import PdfWriter, PdfReader
        prices = {"rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125,
                                  "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}},
                  "minimum_order_paise": 0, "service_fee_paise": 0, "tax_rate_bps": 0,
                  "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0}
        self.assertEqual(self.call("PUT", "/api/admin/settings", {"key": "pricing", "value": prices}, self.admin_headers())[0], 200)
        base = "/api/public/shops/north-copy"
        _, draft = self.call("POST", base + "/drafts", headers={"Idempotency-Key": "layout-draft-001"})
        headers = {"X-Order-Draft": draft["token"]}
        writer = PdfWriter()
        for _ in range(16): writer.add_blank_page(595, 842)
        buff = io.BytesIO(); writer.write(buff); pdf = buff.getvalue()
        boundary = "layout-test"
        def upload(path, data, name="study.pdf"):
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\nContent-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
            return self.call("POST", path, headers=headers, raw=body, content_type=f"multipart/form-data; boundary={boundary}")
        status, doc = upload(base + "/documents", pdf)
        self.assertEqual(status, 201, doc)
        doc_id = doc["documents"][0]["id"]
        route = base + "/documents/" + doc_id
        self.assertEqual(upload(route + "/replace", b"invalid")[0], 422)
        self.assertEqual(self.call("GET", base + "/documents", headers=headers)[1]["documents"][0]["id"], doc_id)
        status, replaced = upload(route + "/replace", pdf, "updated.pdf")
        self.assertEqual(status, 200, replaced)
        doc_id = replaced["document"]["id"]
        route = base + "/documents/" + doc_id
        self.assertEqual(self.call("GET", route + "/preview", headers={"X-Order-Draft": "wrong"})[0], 401)
        self.assertEqual(self.call("GET", route + "/preview", headers={"X-Order-Draft": draft["token"]})[0], 200)
        for n, singles, doubles in ((1,16,8),(2,8,4),(4,4,2)):
            for sides, sheets in (("single", singles), ("double", doubles)):
                status, updated = self.call("PATCH", route + "/settings", {"settings": {"pages_per_sheet": n, "sides": sides}}, headers)
                self.assertEqual(status, 200, updated)
                self.assertEqual(updated["quote"]["items"][0]["physical_sheets"], sheets)
                self.assertEqual(updated["quote"]["total_paise"], sheets * (125 if sides == "double" else 200))
        request = urllib.request.Request(self.base + route + "/preview?page=4", headers=headers)
        with self.client.open(request, timeout=15) as response:
            self.assertEqual(response.headers["X-Preview-Pages"], "4")
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.assertTrue(response.read().startswith(b"\x89PNG"))
        status, placed = self.call("POST", base + "/orders", {"customer_name": "Study user", "customer_phone": "9876543210", "payment_method": "counter"}, {**headers, "Idempotency-Key": "layout-order-001"})
        self.assertEqual(status, 201, placed)
        order_id = placed["order"]["id"]
        self.assertEqual(self.call("GET", route + "/preview", headers=headers)[0], 404)
        admin_route = f"/api/admin/orders/{order_id}/documents/{doc_id}"
        status, prepared = self.call("GET", admin_route + "/print", headers=self.admin_headers())
        self.assertEqual(status, 200, prepared if status != 200 else "")
        self.assertEqual(len(PdfReader(io.BytesIO(prepared)).pages), 4)
        self.assertEqual(self.call("GET", admin_route + "/original", headers=self.admin_headers())[1], pdf)
        self.assertEqual(self.call("GET", admin_route + "/print", headers={**self.admin_headers(), "X-Shop-Slug": "south-copy"})[0], 403)
        with connect() as conn:
            accesses = conn.execute("SELECT shop_id, actor_id, details_json FROM audit_log WHERE action='document.accessed' AND entity_id=?", (doc_id,)).fetchall()
            self.assertEqual(len(accesses), 2)
            self.assertTrue(all(r["shop_id"] == self.shop_id and r["actor_id"] == self.owner_id for r in accesses))
            self.assertEqual({json.loads(r["details_json"])["representation"] for r in accesses}, {"original", "print"})

    def test_optional_binding_is_per_copy_and_requires_finishing_confirmation(self):
        import io
        from pypdf import PdfWriter
        admin = self.admin_headers()
        base = "/api/public/shops/north-copy"
        general = self.call("GET", "/api/admin/settings", headers=admin)[1]["settings"]["general"]
        general["enabled_add_ons"] = ["binding"]
        self.assertEqual(self.call("PUT", "/api/admin/settings", {"key": "general", "value": general}, admin)[0], 200)
        prices = self.call("GET", "/api/admin/settings", headers=admin)[1]["settings"]["pricing"]
        prices.update({"rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125,
                                         "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}},
                       "binding_per_copy_paise": 1500})
        self.assertEqual(self.call("PUT", "/api/admin/settings", {"key": "pricing", "value": prices}, admin)[0], 200)
        shop = self.call("GET", base)[1]["shop"]
        self.assertEqual(shop["add_on_prices_paise"], {"binding": 1500})
        self.assertNotIn("binding", self.call("GET", "/api/public/shops/south-copy")[1]["shop"]["add_ons"])
        _, draft = self.call("POST", base + "/drafts", headers={"Idempotency-Key": "binding-draft-001"})
        headers = {"X-Order-Draft": draft["token"]}
        writer = PdfWriter()
        for _ in range(16): writer.add_blank_page(595, 842)
        buff = io.BytesIO(); writer.write(buff)
        boundary = "binding-test"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"notes.pdf\"\r\nContent-Type: application/pdf\r\n\r\n").encode() + buff.getvalue() + f"\r\n--{boundary}--\r\n".encode()
        status, uploaded = self.call("POST", base + "/documents", headers=headers, raw=body, content_type=f"multipart/form-data; boundary={boundary}")
        self.assertEqual(status, 201, uploaded)
        doc_id = uploaded["documents"][0]["id"]
        route = base + "/documents/" + doc_id + "/settings"
        status, updated = self.call("PATCH", route, {"settings": {"pages_per_sheet": 4, "sides": "double", "copies": 2}}, headers)
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["quote"]["total_paise"], 500)
        status, updated = self.call("PATCH", route, {"settings": {"add_ons": ["binding"]}}, headers)
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["quote"]["total_paise"], 3500)
        self.assertEqual(updated["quote"]["items"][0]["add_on_lines"], [{"service": "binding", "unit_rate_paise": 1500, "copies": 2, "total_paise": 3000}])
        self.assertEqual(updated["quote"]["items"][0]["physical_sheets"], 4)
        self.assertEqual(self.call("PATCH", route, {"settings": {"add_ons": []}}, headers)[1]["quote"]["total_paise"], 500)
        self.assertEqual(self.call("PATCH", route, {"settings": {"add_ons": ["binding"]}}, headers)[0], 200)
        status, placed = self.call("POST", base + "/orders", {"payment_method": "counter"}, {**headers, "Idempotency-Key": "binding-order-001"})
        self.assertEqual(status, 201, placed)
        order = placed["order"]
        self.assertEqual(order["items"][0]["add_ons"], ["binding"])
        track = base + "/orders/" + order["ticket"]
        track_headers = {"X-Tracking-Token": placed["tracking_token"]}
        self.assertEqual(self.call("GET", track, headers=track_headers)[1]["order"]["binding_copies"], 2)
        self.assertEqual(self.call("POST", f"/api/admin/orders/{order['id']}/counter-payment", headers=admin)[0], 200)
        status, jobs = self.call("POST", f"/api/admin/orders/{order['id']}/print-jobs", {"method": "manual"}, admin)
        self.assertEqual(status, 201, jobs)
        job = jobs["jobs"][0]
        confirm = f"/api/admin/print-jobs/{job['id']}/confirm"
        self.assertEqual(self.call("POST", confirm, {}, admin)[0], 422)
        self.assertEqual(self.call("POST", confirm, {"binding_confirmed": "true"}, admin)[0], 422)
        self.assertNotEqual(self.call("GET", track, headers=track_headers)[1]["order"]["status"], "completed")
        self.assertEqual(self.call("POST", confirm, {"binding_confirmed": True}, admin)[0], 200)
        self.assertEqual(self.call("GET", track, headers=track_headers)[1]["order"]["status"], "completed")

    def test_customer_order_counter_payment_and_manual_print_are_connected(self):
        prices = {
            "rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125,
                              "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}},
            "minimum_order_paise": 0, "service_fee_paise": 0, "tax_rate_bps": 0,
            "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0,
        }
        status, result = self.call("PUT", "/api/admin/settings", {"key": "pricing", "value": prices}, self.admin_headers())
        self.assertEqual(status, 200, result)
        status, result = self.call("POST", "/api/public/shops/north-copy/drafts", headers={"Idempotency-Key": "draft-key-001"})
        self.assertEqual(status, 201, result)
        draft_token = result["token"]
        boundary = "----codex-test-boundary"
        pdf = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF"
        multipart = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"notes.pdf\"\r\n"
                     "Content-Type: application/pdf\r\n\r\n").encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        status, result = self.call("POST", "/api/public/shops/north-copy/documents", raw=multipart,
                                   content_type=f"multipart/form-data; boundary={boundary}",
                                   headers={"X-Order-Draft": draft_token})
        self.assertEqual(status, 201, result)
        self.assertEqual(result["documents"][0]["page_count"], 1)
        status, restored = self.call("GET", "/api/public/shops/north-copy/documents",
                                     headers={"X-Order-Draft": draft_token})
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["documents"][0]["original_name"], "notes.pdf")
        status, denied_restore = self.call("GET", "/api/public/shops/north-copy/documents",
                                           headers={"X-Order-Draft": "invalid-draft-token"})
        self.assertEqual(status, 404, denied_restore)
        status, result = self.call("POST", "/api/public/shops/north-copy/quote", headers={"X-Order-Draft": draft_token})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["quote"]["total_paise"], 200)
        status, result = self.call("POST", "/api/public/shops/north-copy/orders",
                                   {"customer_name": "Asha", "customer_phone": "9876543210", "payment_method": "counter",
                                    "total_paise": 1, "payment_status": "paid"},
                                   {"X-Order-Draft": draft_token, "Idempotency-Key": "order-key-001"})
        self.assertEqual(status, 201, result)
        order = result["order"]
        track_token = result["tracking_token"]
        status, track = self.call("GET", f"/api/public/shops/north-copy/orders/{order['ticket']}",
                                  headers={"X-Tracking-Token": track_token})
        self.assertEqual(status, 200, track)
        self.assertEqual(track["order"]["payment_status"], "pending")
        self.assertNotIn("documents", track["order"])
        status, denied = self.call("GET", f"/api/public/shops/south-copy/orders/{order['ticket']}",
                                   headers={"X-Tracking-Token": track_token})
        self.assertEqual(status, 404)
        status, denied = self.call("GET", f"/api/admin/orders/{order['id']}", headers={**self.admin_headers(), "X-Shop-Slug": "south-copy"})
        self.assertEqual(status, 403)
        status, paid = self.call("POST", f"/api/admin/orders/{order['id']}/counter-payment", headers=self.admin_headers())
        self.assertEqual(status, 200, paid)
        self.assertEqual(paid["order"]["payment_status"], "paid")
        status, created = self.call("POST", f"/api/admin/orders/{order['id']}/print-jobs",
                                    {"method": "manual"}, self.admin_headers())
        self.assertEqual(status, 201, created)
        job = created["jobs"][0]
        status, details = self.call("GET", f"/api/admin/orders/{order['id']}", headers=self.admin_headers())
        document_id = details["order"]["documents"][0]["id"]
        status, doc = self.call("GET", f"/api/admin/orders/{order['id']}/documents/{document_id}/download", headers=self.admin_headers())
        self.assertEqual(status, 200)
        self.assertTrue(doc.startswith(b"%PDF-"))
        status, completed = self.call("POST", f"/api/admin/print-jobs/{job['id']}/state",
                                      {"status": "completed"}, self.admin_headers())
        self.assertEqual(status, 200, completed)
        status, track = self.call("GET", f"/api/public/shops/north-copy/orders/{order['ticket']}",
                                  headers={"X-Tracking-Token": track_token})
        self.assertEqual(track["order"]["status"], "completed")
        refund_request = {"amount_paise": 100, "reason": "Short print run", "idempotency_key": "refund-request-001"}
        status, refund = self.call("POST", f"/api/admin/orders/{order['id']}/refunds", refund_request, self.admin_headers())
        self.assertEqual(status, 201, refund)
        self.assertEqual(refund["refund"]["status"], "processed")
        status, repeated = self.call("POST", f"/api/admin/orders/{order['id']}/refunds", refund_request, self.admin_headers())
        self.assertEqual(status, 201, repeated)
        self.assertEqual(repeated["refund"]["id"], refund["refund"]["id"])
        status, payments = self.call("GET", "/api/admin/payments", headers=self.admin_headers())
        self.assertEqual(status, 200, payments)
        self.assertEqual(payments["totals"]["refunds_paise"], 100)
        status, overshoot = self.call("POST", f"/api/admin/orders/{order['id']}/refunds",
                                      {"amount_paise": 101, "reason": "Too much", "idempotency_key": "refund-request-002"},
                                      self.admin_headers())
        self.assertEqual(status, 422, overshoot)
        status, csv_data = self.call("GET", "/api/admin/payments.csv", headers=self.admin_headers())
        self.assertEqual(status, 200)
        self.assertIn(b"refund", csv_data.lower())
        status, activity = self.call("GET", "/api/admin/audit", headers=self.admin_headers())
        self.assertEqual(status, 200, activity)
        self.assertTrue(any(item["action"] == "print.manual.approved" for item in activity["activity"]))

    def test_customer_can_request_page_count_review_and_pay_only_after_owner_confirms_price(self):
        prices = {
            "rates": {"A4": {"bw_simplex_per_side": 250, "bw_duplex_per_sheet": 150,
                              "color_simplex_per_side": 1000, "color_duplex_per_sheet": 700}},
            "minimum_order_paise": 0, "service_fee_paise": 0, "tax_rate_bps": 0,
            "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0,
        }
        status, result = self.call("PUT", "/api/admin/settings", {"key": "pricing", "value": prices}, self.admin_headers())
        self.assertEqual(status, 200, result)
        status, draft = self.call("POST", "/api/public/shops/north-copy/drafts", headers={"Idempotency-Key": "review-draft-001"})
        self.assertEqual(status, 201, draft)
        boundary = "----review-pdf-boundary"
        pdf = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"
        multipart = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"scan.pdf\"\r\n"
                     "Content-Type: application/pdf\r\n\r\n").encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        status, uploaded = self.call("POST", "/api/public/shops/north-copy/documents", raw=multipart,
                                     content_type=f"multipart/form-data; boundary={boundary}",
                                     headers={"X-Order-Draft": draft["token"]})
        self.assertEqual(status, 201, uploaded)
        status, quote = self.call("POST", "/api/public/shops/north-copy/quote", headers={"X-Order-Draft": draft["token"]})
        self.assertEqual(status, 200, quote)
        self.assertTrue(quote["quote"]["needs_review"])
        status, created = self.call("POST", "/api/public/shops/north-copy/orders",
                                    {"customer_name": "Mira", "customer_phone": "9999999999", "payment_method": "review"},
                                    {"X-Order-Draft": draft["token"], "Idempotency-Key": "review-order-001"})
        self.assertEqual(status, 201, created)
        order = created["order"]
        token = created["tracking_token"]
        self.assertEqual(order["status"], "payment_verification")
        self.assertNotIn("payments", created)
        status, track = self.call("GET", f"/api/public/shops/north-copy/orders/{order['ticket']}", headers={"X-Tracking-Token": token})
        self.assertEqual(track["order"]["status"], "payment_verification")
        self.assertEqual(track["order"]["customer_notice"], None)
        status, details = self.call("GET", f"/api/admin/orders/{order['id']}", headers=self.admin_headers())
        self.assertTrue(details["order"]["documents"][0]["needs_review"])
        document_id = details["order"]["documents"][0]["id"]
        status, reviewed = self.call("POST", f"/api/admin/orders/{order['id']}/review",
                                     {"page_counts": {document_id: 8}, "payment_method": "counter"}, self.admin_headers())
        self.assertEqual(status, 200, reviewed)
        self.assertEqual(reviewed["order"]["total_paise"], 2000)
        status, track = self.call("GET", f"/api/public/shops/north-copy/orders/{order['ticket']}", headers={"X-Tracking-Token": token})
        self.assertEqual(track["order"]["status"], "awaiting_payment")
        self.assertIn("₹20.00", track["order"]["customer_notice"])

    def test_super_admin_can_create_suspend_and_activate_shop(self):
        for route in ("shops", "analytics", "activity"):
            self.assertEqual(self.call("GET", "/api/super-admin/" + route)[0], 403)
        self.assertEqual(self.call("POST", "/api/super-admin/shops", {}, self.admin_headers())[0], 403)
        self.assertEqual(self.call("GET", "/platform")[0], 200)
        conn = connect()
        with conn:
            create_super_admin(conn, "platform@example.test", "Platform Admin", "platform admin passphrase 123")
        conn.close()
        status, _ = self.call("POST", "/api/auth/logout", {}, {"X-CSRF-Token": self.csrf})
        self.assertEqual(status, 200)
        status, login = self.call("POST", "/api/auth/login", {
            "email": "platform@example.test", "password": "platform admin passphrase 123",
        })
        self.assertEqual(status, 200, login)
        self.csrf = login["csrf_token"]
        headers = {"X-CSRF-Token": self.csrf}
        status, shops = self.call("GET", "/api/super-admin/shops")
        self.assertEqual(status, 200, shops)
        self.assertEqual(len(shops["shops"]), 2)
        status, created = self.call("POST", "/api/super-admin/shops", {
            "name": "West Campus Copy", "slug": "west-campus-copy", "owner_email": "west@example.test",
            "owner_password": "west owner passphrase 123", "owner_name": "West Owner",
        }, headers)
        self.assertEqual(status, 201, created)
        shop_id = created["shop"]["id"]
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/suspend", {"reason":"test"})[0], 403)
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/suspend", {}, headers)[0], 422)
        status, suspended = self.call("POST", f"/api/super-admin/shops/{shop_id}/suspend", {"reason":"Test onboarding pause"}, headers)
        self.assertEqual(status, 200, suspended)
        self.assertEqual(suspended["shop"]["status"], "suspended")
        status, active = self.call("POST", f"/api/super-admin/shops/{shop_id}/activate", {"reason":"QA reopened shop"}, headers)
        self.assertEqual(status, 200, active)
        self.assertEqual(active["shop"]["status"], "active")
        status, analytics = self.call("GET", "/api/super-admin/analytics")
        self.assertEqual(status, 200, analytics)
        self.assertEqual(analytics["analytics"]["shops"], 3)
        self.assertEqual(analytics["analytics"]["active_shops"], 3)
        self.assertEqual(len(analytics["daily"]), 14)
        self.assertEqual(analytics["billing"]["totals"]["mrr_paise"], 0)
        self.assertEqual(analytics["billing"]["totals"]["trial_shops"], 3)
        self.assertEqual(analytics["analytics"]["gross_paise"], 0)
        self.assertEqual(analytics["analytics"]["agent_count"], 0)
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/support-access", {}, headers)[0], 200)
        status, audit = self.call("GET", "/api/super-admin/activity")
        self.assertEqual(status, 200)
        self.assertTrue({"platform.shop_created", "shop.suspended", "shop.active", "platform.support_access"} <= {row["action"] for row in audit["activity"]})
        self.assertNotIn("west@example.test", json.dumps(analytics))
        self.assertNotIn("passphrase", json.dumps(audit))
        status, _ = self.call("POST", "/api/auth/logout", {}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/api/super-admin/analytics")[0], 401)


    def test_plan_billing_is_admin_only_and_a_paused_shop_refuses_new_uploads(self):
        payment = {"kind": "plan", "plan_id": "starter", "months": 1, "amount_paise": 19900, "method": "upi",
                   "idempotency_key": "http-billing-key"}
        path = f"/api/super-admin/shops/{self.shop_id}/payments"
        self.assertEqual(self.call("POST", path, payment, self.admin_headers())[0], 403)
        status, mine = self.call("GET", "/api/admin/billing", headers=self.admin_headers())
        self.assertEqual((status, mine["usage"]["status"]), (200, "trial"))
        self.assertEqual(self.call("POST", "/api/admin/billing/request", {"plan_id": "starter"})[0], 403)
        status, mine = self.call("POST", "/api/admin/billing/request", {"plan_id": "starter"}, self.admin_headers())
        self.assertEqual((status, mine["usage"]["requested_plan_id"]), (200, "starter"))
        draft = {"Idempotency-Key": "draft-key-before"}
        self.assertEqual(self.call("POST", "/api/public/shops/north-copy/drafts", headers=draft)[0], 201)
        conn = connect()
        conn.execute("UPDATE plans SET monthly_pages = 90")
        stamp = "2026-01-01T00:00:00+00:00"
        conn.execute("UPDATE shop_billing SET trial_started_at = ?", (stamp,))
        conn.execute("INSERT INTO orders(id,shop_id,ticket,tracking_token_hash,payment_method,subtotal_paise,tax_paise,total_paise,"
                     "pricing_snapshot_json,idempotency_key,request_hash,created_at,updated_at) VALUES('o',?,'T','t','counter',1,0,1,'{}','k','h',?,?)",
                     (self.shop_id, stamp, stamp))
        conn.execute("INSERT INTO order_usage VALUES('o', ?, 100, ?)", (self.shop_id, stamp))
        create_super_admin(conn, "platform@example.test", "Platform", "platform passphrase 123")
        conn.close()
        self.assertFalse(self.call("GET", "/api/public/shops/north-copy")[1]["shop"]["available"])
        self.assertTrue(self.call("GET", "/api/public/shops/south-copy")[1]["shop"]["available"])
        status, refused = self.call("POST", "/api/public/shops/north-copy/drafts", headers={"Idempotency-Key": "draft-key-after"})
        self.assertEqual((status, refused["error"]["code"]), (409, "shop_unavailable"))
        _, login = self.call("POST", "/api/auth/login", {"email": "platform@example.test", "password": "platform passphrase 123"})
        headers = {"X-CSRF-Token": login["csrf_token"]}
        self.assertEqual(self.call("POST", path, payment)[0], 403)
        status, created = self.call("POST", path, payment, headers)
        self.assertEqual(status, 201, created)
        self.assertEqual(self.call("POST", "/api/super-admin/shops/missing/payments", {**payment, "idempotency_key": "another-key-1"}, headers)[0], 404)
        billing = self.call("GET", "/api/super-admin/analytics")[1]["billing"]
        self.assertEqual(billing["totals"]["income_total_paise"], 19900)
        self.assertIsNone(billing["shops"][self.shop_id]["requested_plan_id"])
        status, exported = self.call("GET", "/api/super-admin/payments.csv")
        self.assertEqual(status, 200)
        self.assertIn(b"199.00", exported)
        rules = {name: billing["rules"][name] for name in billing["rules"] if name != "trial_plan_id"}
        self.assertEqual(self.call("PATCH", "/api/super-admin/billing-rules", {**rules, "extra_pages": 6000}, headers)[0], 200)
        self.assertEqual(self.call("PATCH", "/api/super-admin/billing-rules", {**rules, "extra_pages": 0}, headers)[0], 422)
        self.assertEqual(self.call("PATCH", "/api/super-admin/plans/pro", {"price_paise": 89900, "monthly_orders": 4000, "monthly_pages": 200000}, headers)[0], 200)
        self.assertEqual(self.call("POST", f"/api/super-admin/payments/{created['payment']['id']}/void", {"reason": "Entered by mistake"}, headers)[0], 200)
        status, page = self.call("GET", "/pricing")
        self.assertEqual(status, 200)
        self.assertIn("₹899".encode(), page)

if __name__ == "__main__":
    unittest.main()
