"""Sign-up and approval, UPI, customer cancellation, reset links and two-step sign-in."""
import base64
import http.cookiejar
import re
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import test_http_workflow as workflow

from smarth_xerox import signin
from smarth_xerox.accounts import create_super_admin
from smarth_xerox.db import connect, migrate
from smarth_xerox.upi import clean_upi_id, payment_request

PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF"
PRICES = {"rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125,
                           "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}},
          "minimum_order_paise": 0, "service_fee_paise": 0, "tax_rate_bps": 0,
          "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0}
SHOP = "/api/public/shops/north-copy"
NEW_SHOP = {"shop_name": "Café Prints", "owner_name": "New Owner", "email": "new@example.test", "phone": "+91 98765 43210",
            "address": "1 Test Road", "password": "a brand new passphrase", "accept_terms": True}


class OnboardingTests(unittest.TestCase):
    setUp_server = workflow.HttpWorkflowTests.setUp
    tearDown = workflow.HttpWorkflowTests.tearDown
    call = workflow.HttpWorkflowTests.call
    admin_headers = workflow.HttpWorkflowTests.admin_headers

    def setUp(self):
        self.setUp_server()
        self.orders_made = 0

    def fresh_browser(self):
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def sign_in(self, email, password, **extra):
        self.fresh_browser()
        status, body = self.call("POST", "/api/auth/login", {"email": email, "password": password, **extra})
        self.csrf = body.get("csrf_token", "")
        return status, body

    def sign_in_admin(self):
        with connect() as conn:
            if not conn.execute("SELECT 1 FROM users WHERE global_role = 'super_admin'").fetchone():
                create_super_admin(conn, "admin@example.test", "Admin", "platform admin passphrase")
        self.assertEqual(self.sign_in("admin@example.test", "platform admin passphrase")[0], 200)
        return {"X-CSRF-Token": self.csrf}

    def save(self, key, value):
        return self.call("PUT", "/api/admin/settings", {"key": key, "value": value}, self.admin_headers())

    def turn_on_upi(self, upi_id="north@okaxis"):
        self.assertEqual(self.save("pricing", PRICES)[0], 200)
        general = self.call("GET", "/api/admin/settings", headers=self.admin_headers())[1]["settings"]["general"]
        self.assertEqual(self.save("general", {**general, "upi_id": upi_id})[0], 200)

    def place(self, method="upi", expect=201):
        self.orders_made += 1
        key = f"onboarding-{self.orders_made:04}"
        _, draft = self.call("POST", SHOP + "/drafts", headers={"Idempotency-Key": key})
        headers = {"X-Order-Draft": draft["token"]}
        body = b'--b\r\nContent-Disposition: form-data; name="files"; filename="a.pdf"\r\nContent-Type: application/pdf\r\n\r\n' + PDF + b"\r\n--b--\r\n"
        self.assertEqual(self.call("POST", SHOP + "/documents", headers=headers, raw=body, content_type="multipart/form-data; boundary=b")[0], 201)
        status, placed = self.call("POST", SHOP + "/orders", {"payment_method": method}, {**headers, "Idempotency-Key": key + "-order"})
        self.assertEqual(status, expect, placed)
        if status != 201:
            return placed
        placed["path"] = f"{SHOP}/orders/{placed['order']['ticket']}"
        placed["headers"] = {"X-Tracking-Token": placed["tracking_token"]}
        return placed

    # ---------- Sign-up ----------

    def test_new_shop_stays_closed_until_the_admin_approves_it(self):
        self.fresh_browser()
        for change in ({"accept_terms": False}, {"accept_terms": "yes"}, {"phone": "12345"}, {"password": "short"},
                       {"address": " "}, {"email": "owner@example.test"}, {"shop_name": 7}):
            status, body = self.call("POST", "/api/auth/signup", {**NEW_SHOP, **change})
            self.assertEqual(status, 422, (change, body))
        status, made = self.call("POST", "/api/auth/signup", NEW_SHOP)
        self.assertEqual(status, 201, made)
        self.assertEqual(made["user"]["global_role"], "shop_user")
        shop = self.call("GET", "/api/auth/me")[1]["shops"][0]
        self.assertEqual((shop["slug"], shop["role"]), ("cafe-prints", "owner"))
        self.assertNotIn("cafe-prints", str(self.call("GET", "/api/public/default-shop")[1]))
        public = "/api/public/shops/cafe-prints"
        self.assertFalse(self.call("GET", public)[1]["shop"]["approved"])
        self.assertGreaterEqual(self.call("POST", public + "/drafts", headers={"Idempotency-Key": "closed-shop-01"})[0], 400)
        own = {"X-CSRF-Token": made["csrf_token"], "X-Shop-Slug": "cafe-prints"}
        setup = self.call("GET", "/api/admin/dashboard", headers=own)[1]
        setup = setup.get("setup") or setup["dashboard"]["setup"]
        self.assertEqual((setup["profile"], setup["prices"], setup["approved"]), (True, False, False))

        with connect() as conn:
            shop_id = conn.execute("SELECT id FROM shops WHERE slug = 'cafe-prints'").fetchone()[0]
            old = (datetime.now(timezone.utc) - timedelta(days=12)).isoformat(timespec="seconds")
            conn.execute("UPDATE shop_billing SET trial_started_at = ?, trial_ends_at = ? WHERE shop_id = ?", (old, old, shop_id))
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/approve", {}, own)[0], 403)
        admin = self.sign_in_admin()
        self.assertEqual(self.call("GET", "/api/super-admin/analytics")[1]["billing"]["totals"]["waiting_shops"], 1)
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/approve", {}, admin)[0], 200)
        self.assertEqual(self.call("POST", f"/api/super-admin/shops/{shop_id}/approve", {}, admin)[0], 409)
        self.assertTrue(self.call("GET", public)[1]["shop"]["approved"])
        self.assertEqual(self.call("POST", public + "/drafts", headers={"Idempotency-Key": "open-shop-0001"})[0], 201)
        with connect() as conn:
            ends = datetime.fromisoformat(conn.execute("SELECT trial_ends_at FROM shop_billing WHERE shop_id = ?", (shop_id,)).fetchone()[0])
        self.assertGreater(ends - datetime.now(timezone.utc), timedelta(days=28))

    def test_admin_can_close_sign_up(self):
        admin = self.sign_in_admin()
        rules = self.call("GET", "/api/super-admin/analytics")[1]["billing"]["rules"]
        rules.pop("trial_plan_id", None)
        path = "/api/super-admin/billing-rules"
        self.assertEqual(self.call("PATCH", path, {**rules, "signups_open": "no"}, admin)[0], 422)
        self.assertEqual(self.call("PATCH", path, {**rules, "upi_id": "not a upi id"}, admin)[0], 422)
        self.assertEqual(self.call("PATCH", path, {**rules, "signups_open": False, "upi_id": "blue@okaxis"}, admin)[0], 200)
        self.assertNotIn(b'href="/signup"', self.call("GET", "/pricing")[1])
        self.fresh_browser()
        self.assertEqual(self.call("POST", "/api/auth/signup", NEW_SHOP)[0], 422)

    # ---------- UPI ----------

    def test_a_upi_claim_never_marks_an_order_paid(self):
        self.place("upi", expect=422)
        self.turn_on_upi()
        placed = self.place()
        order = placed["order"]
        self.assertEqual(order["upi"]["upi_id"], "north@okaxis")
        self.assertIn("&am=2.00&cu=INR", order["upi"]["uri"])
        self.assertTrue(order["upi"]["qr"].startswith("data:image/svg+xml;base64,"))
        paid = placed["path"] + "/upi-paid"
        self.assertEqual(self.call("POST", paid, {}, {"X-Tracking-Token": "x" * 43})[0], 404)
        self.assertEqual(self.call("POST", paid, {"reference": "<script>"}, placed["headers"])[0], 422)
        for _ in range(2):
            status, body = self.call("POST", paid, {"reference": "412345678901"}, placed["headers"])
            self.assertEqual(status, 200, body)
        self.assertEqual((body["order"]["payment_status"], body["order"]["status"]), ("pending", "awaiting_payment"))
        self.assertTrue(body["order"]["payment_claimed_at"])
        self.assertFalse(body["order"]["can_cancel"])
        admin = self.admin_headers()
        notes = self.call("GET", "/api/admin/notifications", headers=admin)[1]["notifications"]
        self.assertEqual([row["title"] for row in notes].count("Check a UPI payment"), 1)
        self.assertEqual(self.call("GET", "/api/admin/orders", headers=admin)[1]["orders"][0]["payment_claimed"], 1)
        with connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM order_usage").fetchone()[0], 0)

        receive = f"/api/admin/orders/{order['id']}/counter-payment"
        self.assertEqual(self.call("POST", receive, {"method": "card"}, admin)[0], 422)
        self.assertEqual(self.call("POST", receive, {"method": "upi"}, admin)[0], 200)
        cash = self.place("counter")
        self.assertIsNone(cash["order"].get("upi"))
        self.assertEqual(self.call("POST", f"/api/admin/orders/{cash['order']['id']}/counter-payment", {"method": "cash"}, admin)[0], 200)
        totals = self.call("GET", "/api/admin/payments", headers=admin)[1]["totals"]
        self.assertEqual((totals["upi_paise"], totals["counter_paise"]), (200, 200))
        self.assertIn(b"412345678901", self.call("GET", "/api/admin/payments.csv", headers=admin)[1])
        self.assertEqual(self.call("POST", "/api/admin/notifications/read-all", {}, admin)[0], 200)
        notes = self.call("GET", "/api/admin/notifications", headers=admin)[1]["notifications"]
        self.assertTrue(all(row["read_at"] for row in notes))

    def test_only_the_shop_owner_can_change_where_money_goes(self):
        self.turn_on_upi()
        general = self.call("GET", "/api/admin/settings", headers=self.admin_headers())[1]["settings"]["general"]
        self.assertEqual(self.save("general", {**general, "upi_id": "bad id"})[0], 422)
        staff = {"name": "Staff", "email": "staff@example.test", "password": "a staff member passphrase", "permissions": {"settings.manage": True}}
        self.assertEqual(self.call("POST", "/api/admin/staff", staff, self.admin_headers())[0], 201)
        for email, password in (("staff@example.test", "a staff member passphrase"), ("admin@example.test", "platform admin passphrase")):
            if email.startswith("admin"):
                self.sign_in_admin()
            else:
                self.sign_in(email, password)
            self.assertEqual(self.save("general", {**general, "upi_id": "thief@okaxis"})[0], 403, email)
            self.assertEqual(self.call("GET", SHOP)[1]["shop"]["upi_available"], True)
        with connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM audit_log WHERE action = 'settings.upi_id_changed'").fetchone()[0], 1)

    def test_upi_ids_and_links(self):
        for good in ("shop@okaxis", "98765.43210-a_b@ybl", " shop@okaxis ", ""):
            self.assertEqual(clean_upi_id(good), good.strip())
        for bad in (None, "shop", "shop@", "@okaxis", "a b@okaxis", "shop@ok&am=1", "shop@okaxis?x", "é@okaxis"):
            with self.assertRaises(ValueError):
                clean_upi_id(bad)
        request = payment_request("a" * 30 + "@okhdfcbank", "Sharma & Sons Xerox " * 4, 123405, "BQ-20261222-0001")
        self.assertIn("&am=1234.05&", request["uri"])
        self.assertNotIn("& ", request["uri"])
        self.assertTrue(request["qr"])

    # ---------- Customer cancellation ----------

    def test_customer_can_cancel_only_before_payment(self):
        self.turn_on_upi()
        first = self.place("counter")
        cancel = first["path"] + "/cancel"
        self.assertEqual(self.call("POST", cancel, {}, {"X-Tracking-Token": "x" * 43})[0], 404)
        for _ in range(2):
            status, body = self.call("POST", cancel, {}, first["headers"])
            self.assertEqual((status, body["order"]["status"]), (200, "cancelled"))
        self.assertEqual(self.call("POST", f"/api/admin/orders/{first['order']['id']}/counter-payment", {"method": "cash"}, self.admin_headers())[0], 422)
        paid = self.place("counter")
        self.assertEqual(self.call("POST", f"/api/admin/orders/{paid['order']['id']}/counter-payment", {"method": "cash"}, self.admin_headers())[0], 200)
        claimed = self.place()
        self.assertEqual(self.call("POST", claimed["path"] + "/upi-paid", {}, claimed["headers"])[0], 200)
        for order in (paid, claimed):
            self.assertEqual(self.call("POST", order["path"] + "/cancel", {}, order["headers"])[0], 422)

    # ---------- Reset links ----------

    def token(self, body):
        self.assertTrue(body["url"].startswith(self.base + "/reset#"), body)
        return body["url"].split("#")[1]

    def test_reset_link_works_once_and_ends_other_sessions(self):
        with connect() as conn:
            conn.execute("UPDATE users SET totp_secret = 'JBSWY3DPEHPK3PXP', totp_enabled_at = created_at WHERE id = ?", (self.owner_id,))
        owner_client = self.client
        admin = self.sign_in_admin()
        path = f"/api/super-admin/shops/{self.shop_id}/owner-reset-link"
        first = self.token(self.call("POST", path, {}, admin)[1])
        second = self.token(self.call("POST", path, {}, admin)[1])
        self.fresh_browser()
        new = "a replacement passphrase"
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": first, "new_password": new})[0], 410)
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": second, "new_password": "short"})[0], 422)
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": second, "new_password": new})[0], 200)
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": second, "new_password": new})[0], 410)
        self.client = owner_client
        self.assertEqual(self.call("GET", "/api/auth/me")[0], 401)
        self.assertEqual(self.sign_in("owner@example.test", "a long and unique passphrase")[0], 401)
        self.assertEqual(self.sign_in("owner@example.test", new)[0], 200)

    def test_reset_link_scope_and_expiry(self):
        staff = {"name": "Staff", "email": "staff@example.test", "password": "a staff member passphrase", "permissions": {}}
        staff_id = self.call("POST", "/api/admin/staff", staff, self.admin_headers())[1]["staff"]["id"]
        make = "/api/admin/staff/{}/reset-link"
        self.assertEqual(self.call("POST", make.format(staff_id), {})[0], 403)
        for other in (self.owner_id, self.other_owner, "missing"):
            self.assertEqual(self.call("POST", make.format(other), {}, self.admin_headers())[0], 404)
        token = self.token(self.call("POST", make.format(staff_id), {}, self.admin_headers())[1])
        with connect() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM password_resets WHERE token_hash = ?", (token,)).fetchone())
            conn.execute("UPDATE password_resets SET expires_at = '2020-01-01T00:00:00+00:00'")
        self.assertEqual(self.call("POST", "/api/auth/reset", {"token": token, "new_password": "a replacement passphrase"})[0], 410)
        with connect() as conn:
            conn.execute("INSERT INTO shop_members(shop_id, user_id, role, permissions_json, created_at) VALUES (?, ?, 'staff', '{}', 'x')", (self.other_shop, staff_id))
        self.assertEqual(self.call("POST", make.format(staff_id), {}, self.admin_headers())[0], 422)

    # ---------- Two-step sign-in ----------

    def test_totp_matches_the_published_vectors(self):
        secret = base64.b32encode(b"12345678901234567890").decode()
        for moment, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
            self.assertEqual(signin._code(secret, moment // 30), code)
            self.assertEqual(signin._matching_step(secret, code, moment + 30), moment // 30)
            self.assertIsNone(signin._matching_step(secret, code, moment + 90))

    def test_two_step_sign_in(self):
        headers, password = self.admin_headers(), "a long and unique passphrase"
        self.assertEqual(self.call("POST", "/api/auth/two-step/start", {"password": "wrong password here"}, headers)[0], 401)
        secret = self.call("POST", "/api/auth/two-step/start", {"password": password}, headers)[1]["secret"]
        self.assertEqual(self.call("POST", "/api/auth/two-step/enable", {"code": "abc"}, headers)[0], 422)
        code = signin._code(secret, int(time.time() // 30))
        status, body = self.call("POST", "/api/auth/two-step/enable", {"code": code}, headers)
        self.assertEqual(status, 200, body)
        recovery = body["recovery_codes"]
        self.assertEqual(len(set(recovery)), 8)
        self.assertTrue(self.call("GET", "/api/auth/me")[1]["user"]["two_step"])

        def code_of(result):
            return result[0], (result[1].get("error") or {}).get("code")
        self.assertEqual(code_of(self.sign_in("owner@example.test", password)), (401, "two_step_required"))
        self.assertEqual(code_of(self.sign_in("owner@example.test", password, code=code)), (401, "two_step_invalid"), "a used code must not work again")
        self.assertNotEqual(code_of(self.sign_in("owner@example.test", "wrong password here", code=recovery[1]))[1], "two_step_invalid")
        self.assertEqual(self.sign_in("owner@example.test", password, code=recovery[0])[0], 200)
        self.assertEqual(code_of(self.sign_in("owner@example.test", password, code=recovery[0]))[0], 401)
        self.assertEqual(self.sign_in("owner@example.test", password, code=recovery[1].upper())[0], 200)
        off = {"password": password, "code": recovery[2]}
        self.assertEqual(self.call("POST", "/api/auth/two-step/disable", off, self.admin_headers())[0], 200)
        self.assertEqual(self.sign_in("owner@example.test", password)[0], 200)

    def test_wrong_codes_reach_the_sign_in_limit(self):
        with connect() as conn:
            conn.execute("UPDATE users SET totp_secret = 'JBSWY3DPEHPK3PXP', totp_enabled_at = created_at WHERE id = ?", (self.owner_id,))
        statuses = [self.sign_in("owner@example.test", "a long and unique passphrase", code="zzz")[0] for _ in range(15)]
        self.assertEqual(statuses[0], 401)
        self.assertEqual(statuses[-1], 429)


class ExistingDataTests(unittest.TestCase):
    def test_shops_from_before_approval_stay_open(self):
        source = Path(__file__).resolve().parents[1] / "migrations"
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "old.sqlite3"
            conn = connect(database)
            conn.execute("CREATE TABLE schema_migrations(name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            for script in sorted(source.glob("*.sql"))[:6]:
                conn.executescript(script.read_text())
                conn.execute("INSERT INTO schema_migrations VALUES (?, 'x')", (script.name,))
            conn.execute("INSERT INTO shops(id, slug, name, created_at) VALUES ('s', 'old-shop', 'Old', '2026-01-01T00:00:00+00:00')")
            conn.commit()
            conn.close()
            migrate(database)
            conn = connect(database)
            self.assertEqual(conn.execute("SELECT approved_at FROM shops").fetchone()[0], "2026-01-01T00:00:00+00:00")
            conn.close()


if __name__ == "__main__":
    unittest.main()
