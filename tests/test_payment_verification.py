import hashlib
import hmac
import http.cookiejar
import io
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

import app as server_app
from pypdf import PdfWriter
from smarth_xerox import config, db, postgres
from smarth_xerox.accounts import DEFAULT_SETTINGS, save_setting, setup_shop, shop_settings
from smarth_xerox.cache import CACHE
from smarth_xerox.documents import add_document
from smarth_xerox.orders import create_draft
from smarth_xerox.printing import (
    add_shop_printer,
    authenticate_agent,
    claim_next_job,
    create_pairing_code,
    pair_agent,
    update_heartbeat,
)


def _sample_pdf(pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=300, height=400)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class PaymentVerificationFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = (
            config.DATABASE,
            config.STORAGE,
            config.PUBLIC_BASE_URL,
            config.ALLOW_LOCAL_PRINTER_SCAN,
            server_app.application,
        )
        config.DATABASE = Path(self.temp.name) / "payment_verify.sqlite3"
        config.STORAGE = Path(self.temp.name) / "private"
        config.ALLOW_LOCAL_PRINTER_SCAN = False
        CACHE.clear_local()
        db.migrate()
        with closing(db.connect()) as conn, db.atomic(conn):
            self.shop_id, self.owner_id = setup_shop(
                conn, "Blue Print Shop", "blue-print", "owner@blue.test", "owner long passphrase 1234",
            )
            save_setting(conn, self.shop_id, "pricing", {
                "rates": {
                    "A4": {
                        "bw_simplex_per_side": 200,
                        "bw_duplex_per_sheet": 300,
                        "color_simplex_per_side": 1000,
                        "color_duplex_per_sheet": 1800,
                    }
                },
                "minimum_order_paise": 0,
                "service_fee_paise": 0,
                "tax_rate_bps": 0,
                "binding_per_copy_paise": 0,
                "stapling_per_copy_paise": 0,
            }, self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg = shop_settings(conn, self.shop_id)
            cfg["general"].update(
                cash_allowed=True,
                upi_id="blueprint@okicici",
                require_upi_reference=True,
                upi_webhook_secret="",
            )
            save_setting(conn, self.shop_id, "general", cfg["general"], self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg["printing"].update(
                mode="automatic",
                automatic_enabled=True,
                manual_approval=True,
                approve_color=False,
                approve_large_jobs=False,
            )
            save_setting(conn, self.shop_id, "printing", cfg["printing"], self.owner_id, tuple(DEFAULT_SETTINGS))
            add_shop_printer(conn, self.shop_id, self.owner_id, {
                "name": "Canon L3110",
                "display_name": "Canon L3110 B&W",
                "role": "bw",
                "enabled": True,
                "duplex": False,
                "paper_sizes": ["A4"],
            })
            add_shop_printer(conn, self.shop_id, self.owner_id, {
                "name": "HP 540 Color",
                "display_name": "HP 540 Color",
                "role": "color",
                "enabled": True,
                "duplex": True,
                "paper_sizes": ["A4"],
            })
            code, _ = create_pairing_code(conn, self.shop_id, self.owner_id)
            paired = pair_agent(conn, code, "Counter PC")
            self.agent_token = paired["token"]
            agent = authenticate_agent(conn, self.agent_token)
            update_heartbeat(conn, agent, "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "color": False, "duplex": False, "paper_sizes": ["A4"]},
                {"name": "HP 540 Color", "status": "ready", "color": True, "duplex": True, "paper_sizes": ["A4"]},
            ])
        server_app.application = server_app.Application()
        self.server = server_app.BoundedHTTPServer(("127.0.0.1", 0), server_app.RequestHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        config.PUBLIC_BASE_URL = f"http://127.0.0.1:{self.server.server_port}"
        self.base = config.PUBLIC_BASE_URL

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        (config.DATABASE, config.STORAGE, config.PUBLIC_BASE_URL, config.ALLOW_LOCAL_PRINTER_SCAN, server_app.application) = self.old
        CACHE.clear_local()
        db.close_pools()
        self.temp.cleanup()

    def _client(self):
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _call(self, client, method, path, body=None, headers=None, raw_body: bytes | None = None):
        data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={**({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})},
        )
        try:
            resp = client.open(req, timeout=5)
        except urllib.error.HTTPError as err:
            resp = err
        raw = resp.read()
        resp.close()
        return resp.status, json.loads(raw) if raw else {}

    def _place_customer_order(self, client, *, name: str, payment_method: str, color: str = "bw", idem: str = "ord-1"):
        with closing(db.connect()) as conn, db.atomic(conn):
            cfg = shop_settings(conn, self.shop_id)
            draft, token = create_draft(conn, self.shop_id, f"draft-{idem}")
            doc = add_document(conn, self.shop_id, draft["id"], f"{name}.pdf", _sample_pdf(2), cfg)
        st, patched = self._call(
            client,
            "PATCH",
            f"/api/public/shops/blue-print/documents/{doc['id']}/settings",
            {"settings": {"color": color, "sides": "single", "copies": 1}},
            {"X-Order-Draft": token},
        )
        self.assertEqual(st, 200)
        quote = patched["quote"]
        st, placed = self._call(
            client,
            "POST",
            "/api/public/shops/blue-print/orders",
            {
                "customer_name": name,
                "customer_phone": "9876543210",
                "payment_method": payment_method,
                "quote_revision": quote["quote_revision"],
                "accepted_total_paise": quote["total_paise"],
            },
            {"X-Order-Draft": token, "Idempotency-Key": idem},
        )
        self.assertEqual(st, 201)
        return placed["order"], placed["tracking_token"]

    def _job_count(self, order_id: str) -> int:
        with closing(db.connect()) as conn:
            return conn.execute("SELECT count(*) FROM print_jobs WHERE shop_id = ? AND order_id = ?", (self.shop_id, order_id)).fetchone()[0]

    def test_upi_verification_utr_uniqueness_rejection_and_manual_verify_dispatch(self):
        customer = self._client()
        owner = self._client()
        st, pub = self._call(customer, "GET", "/api/public/shops/blue-print")
        self.assertEqual(st, 200)
        self.assertTrue(pub["shop"]["upi_available"])
        self.assertTrue(pub["shop"]["require_upi_reference"])
        self.assertNotIn("upi_webhook_secret", pub["shop"])

        order1, tok1 = self._place_customer_order(customer, name="Asha", payment_method="upi", color="color", idem="ord-upi-1")
        self.assertEqual(order1["status"], "awaiting_payment")
        self.assertEqual(order1["payment_status"], "pending")
        self.assertEqual(order1["upi"]["txn_ref"], order1["ticket"])
        self.assertIn(f"tr={order1['ticket']}", order1["upi"]["uri"])
        self.assertEqual(self._job_count(order1["id"]), 0)

        # require_upi_reference=True rejects empty UTR claims.
        st, err = self._call(
            customer, "POST", f"/api/public/shops/blue-print/orders/{order1['ticket']}/upi-paid",
            {"reference": ""}, {"X-Tracking-Token": tok1},
        )
        self.assertEqual(st, 422)
        self.assertIn("UTR", err["error"]["message"])

        # Valid UTR claim marks claimed_at + payment_reference, but NEVER pays or queues print jobs!
        st, claimed = self._call(
            customer, "POST", f"/api/public/shops/blue-print/orders/{order1['ticket']}/upi-paid",
            {"reference": "412345678901"}, {"X-Tracking-Token": tok1},
        )
        self.assertEqual(st, 200)
        self.assertEqual(claimed["order"]["status"], "awaiting_payment")
        self.assertEqual(claimed["order"]["payment_status"], "pending")
        self.assertEqual(claimed["order"]["payment_reference"], "412345678901")
        self.assertEqual(self._job_count(order1["id"]), 0)

        # Second order attempting to reuse or replay the exact same UTR (case-insensitive) is blocked!
        order2, tok2 = self._place_customer_order(customer, name="Ravi", payment_method="upi", color="bw", idem="ord-upi-2")
        st, dup_err = self._call(
            customer, "POST", f"/api/public/shops/blue-print/orders/{order2['ticket']}/upi-paid",
            {"reference": "412345678901"}, {"X-Tracking-Token": tok2},
        )
        self.assertEqual(dup_err["error"]["message"].find(order1["ticket"]) >= 0, True)
        self.assertEqual(st, 422)
        self.assertEqual(self._job_count(order2["id"]), 0)

        # Owner logs in, rejects mistyped claim on order1, verifying note surfaces on customer tracking.
        st, login_o = self._call(owner, "POST", "/api/auth/login", {"email": "owner@blue.test", "password": "owner long passphrase 1234"})
        self.assertEqual(st, 200)
        csrf = login_o["csrf_token"]
        st, rej = self._call(
            owner, "POST", f"/api/admin/orders/{order1['id']}/payment-reject",
            {"reason": "UTR not found in GPay statement"}, {"X-CSRF-Token": csrf},
        )
        self.assertEqual(st, 200)
        st, tr1 = self._call(customer, "GET", f"/api/public/shops/blue-print/orders/{order1['ticket']}", None, {"X-Tracking-Token": tok1})
        self.assertEqual(st, 200)
        self.assertIsNone(tr1["order"]["payment_claimed_at"])
        self.assertIsNone(tr1["order"]["payment_reference"])
        self.assertEqual(tr1["order"]["payment_verification_note"], "UTR not found in GPay statement")
        self.assertEqual(self._job_count(order1["id"]), 0)

        # Customer fixes UTR and submits again -> owner approves & prints immediately (HP 540 Color for color job).
        st, _ = self._call(
            customer, "POST", f"/api/public/shops/blue-print/orders/{order1['ticket']}/upi-paid",
            {"reference": "499988887777"}, {"X-Tracking-Token": tok1},
        )
        self.assertEqual(st, 200)
        st, paid = self._call(
            owner, "POST", f"/api/admin/orders/{order1['id']}/counter-payment",
            {"method": "upi", "reference": "499988887777", "accept_and_print": True}, {"X-CSRF-Token": csrf},
        )
        self.assertEqual(st, 200)
        self.assertEqual(paid["order"]["payment_status"], "paid")
        self.assertEqual(paid["order"]["status"], "queued")
        with closing(db.connect()) as conn, db.atomic(conn):
            job = conn.execute("SELECT id, routing_reason, status FROM print_jobs WHERE shop_id = ? AND order_id = ?", (self.shop_id, order1["id"])).fetchone()
            pay = conn.execute("SELECT verified_by, customer_reference, verification_note FROM payments WHERE shop_id = ? AND order_id = ?", (self.shop_id, order1["id"])).fetchone()
            claimed = claim_next_job(conn, authenticate_agent(conn, self.agent_token), shop_settings(conn, self.shop_id))
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "queued")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(claimed["printer"], "HP 540 Color")
        self.assertEqual(pay["verified_by"], f"staff:{self.owner_id}")
        self.assertEqual(pay["customer_reference"], "499988887777")
        self.assertIsNone(pay["verification_note"])

    def test_signed_upi_webhook_auto_verifies_dispatches_and_protects_secret(self):
        customer = self._client()
        owner = self._client()
        staff = self._client()

        st, login_o = self._call(owner, "POST", "/api/auth/login", {"email": "owner@blue.test", "password": "owner long passphrase 1234"})
        self.assertEqual(st, 200)
        owner_csrf = login_o["csrf_token"]

        # Provision staff with settings.manage role, verify owner-only secret isolation.
        st, _ = self._call(owner, "POST", "/api/admin/staff", {
            "name": "Manager", "email": "mgr@blue.test", "password": "manager long passphrase 123",
            "permissions": {"settings.manage": True, "orders.view": True, "payments.manage": True},
        }, {"X-CSRF-Token": owner_csrf})
        self.assertEqual(st, 201)
        st, cur_set = self._call(owner, "GET", "/api/admin/settings")
        self.assertEqual(st, 200)
        secret = "whsec_shop_live_secret_9876543210"
        gen = {**cur_set["settings"]["general"], "upi_webhook_secret": secret, "require_upi_reference": False}
        st, _ = self._call(owner, "PUT", "/api/admin/settings", {"key": "general", "value": gen}, {"X-CSRF-Token": owner_csrf})
        self.assertEqual(st, 200)

        st, login_s = self._call(staff, "POST", "/api/auth/login", {"email": "mgr@blue.test", "password": "manager long passphrase 123"})
        self.assertEqual(st, 200)
        staff_csrf = login_s["csrf_token"]
        st, staff_set = self._call(staff, "GET", "/api/admin/settings")
        self.assertEqual(st, 200)
        self.assertEqual(staff_set["settings"]["general"]["upi_webhook_secret"], "")
        self.assertTrue(staff_set["payments"]["upi_webhook_configured"])
        st, _ = self._call(staff, "PUT", "/api/admin/settings", {
            "key": "general",
            "value": {**staff_set["settings"]["general"], "upi_webhook_secret": "hijack_secret_123456"},
        }, {"X-CSRF-Token": staff_csrf})
        self.assertEqual(st, 403)

        order, tok = self._place_customer_order(customer, name="Kiran", payment_method="upi", color="bw", idem="ord-hook-1")
        self.assertEqual(self._job_count(order["id"]), 0)

        # Invalid HMAC signature must fail 403 with zero side effects.
        bad_body = json.dumps({"ticket": order["ticket"], "utr": "501234567890", "amount_paise": order["total_paise"]}).encode()
        st, _ = self._call(customer, "POST", "/api/public/shops/blue-print/upi-webhook", None, {"X-UPI-Signature": "deadbeef"}, raw_body=bad_body)
        self.assertEqual(st, 403)
        self.assertEqual(self._job_count(order["id"]), 0)

        # Signed mismatching amount never marks paid or queues jobs.
        underpay_body = json.dumps({"ticket": order["ticket"], "utr": "501234567890", "amount_paise": max(100, order["total_paise"] - 100)}).encode()
        sig_under = hmac.new(secret.encode(), underpay_body, hashlib.sha256).hexdigest()
        st, under_res = self._call(customer, "POST", "/api/public/shops/blue-print/upi-webhook", None, {"X-UPI-Signature": f"sha256={sig_under}"}, raw_body=underpay_body)
        self.assertEqual(st, 200)
        self.assertEqual(under_res["result"], "amount_mismatch")
        self.assertEqual(self._job_count(order["id"]), 0)

        # Valid signed credit marks paid, verifies by upi_webhook, and dispatches B&W printer automatically!
        exact_body = json.dumps({"ticket": order["ticket"], "utr": "501234567890", "amount_paise": order["total_paise"]}).encode()
        sig_exact = hmac.new(secret.encode(), exact_body, hashlib.sha256).hexdigest()
        st, ok_res = self._call(customer, "POST", "/api/public/shops/blue-print/upi-webhook", None, {"X-UPI-Signature": sig_exact}, raw_body=exact_body)
        self.assertEqual(st, 200)
        self.assertEqual(ok_res["result"], "paid")
        self.assertEqual(ok_res["status"], "queued")
        with closing(db.connect()) as conn, db.atomic(conn):
            job = conn.execute("SELECT id, routing_reason, status FROM print_jobs WHERE shop_id = ? AND order_id = ?", (self.shop_id, order["id"])).fetchone()
            pay = conn.execute("SELECT verified_by, customer_reference, verification_note FROM payments WHERE shop_id = ? AND order_id = ?", (self.shop_id, order["id"])).fetchone()
            claimed = claim_next_job(conn, authenticate_agent(conn, self.agent_token), shop_settings(conn, self.shop_id))
        self.assertEqual(job["status"], "queued")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(claimed["printer"], "Canon L3110")
        self.assertEqual(pay["verified_by"], "upi_webhook")
        self.assertEqual(pay["customer_reference"], "501234567890")
        self.assertIsNone(pay["verification_note"])

        # Replaying identical webhook event is idempotent and does not duplicate print jobs.
        st, replay_res = self._call(customer, "POST", "/api/public/shops/blue-print/upi-webhook", None, {"X-UPI-Signature": sig_exact}, raw_body=exact_body)
        self.assertEqual(st, 200)
        self.assertEqual(replay_res["result"], "already_paid")
        self.assertEqual(self._job_count(order["id"]), 1)

        # Reusing that already-paid UTR against a DIFFERENT order fails 422 and never prints.
        other_order, _ = self._place_customer_order(customer, name="Nikhil", payment_method="upi", color="bw", idem="ord-hook-2")
        hijack_body = json.dumps({"ticket": other_order["ticket"], "utr": "501234567890", "amount_paise": other_order["total_paise"]}).encode()
        sig_hijack = hmac.new(secret.encode(), hijack_body, hashlib.sha256).hexdigest()
        st, hijack_err = self._call(customer, "POST", "/api/public/shops/blue-print/upi-webhook", None, {"X-UPI-Signature": sig_hijack}, raw_body=hijack_body)
        self.assertEqual(st, 422)
        self.assertIn(order["ticket"], hijack_err["error"]["message"])
        self.assertEqual(self._job_count(other_order["id"]), 0)

        # Customer tracking sees verified/queued state without refresh glitches.
        st, tr = self._call(customer, "GET", f"/api/public/shops/blue-print/orders/{order['ticket']}", None, {"X-Tracking-Token": tok})
        self.assertEqual(st, 200)
        self.assertEqual(tr["order"]["payment_status"], "paid")
        self.assertEqual(tr["order"]["status"], "queued")

    def test_cash_order_stays_pending_until_owner_manual_acceptance_and_pending_queue(self):
        customer = self._client()
        owner = self._client()

        cash_order, cash_tok = self._place_customer_order(customer, name="Meera", payment_method="counter", color="bw", idem="ord-cash-1")
        upi_order, upi_tok = self._place_customer_order(customer, name="Dev", payment_method="upi", color="color", idem="ord-upi-q")
        st, _ = self._call(
            customer, "POST", f"/api/public/shops/blue-print/orders/{upi_order['ticket']}/upi-paid",
            {"reference": "411122223333"}, {"X-Tracking-Token": upi_tok},
        )
        self.assertEqual(st, 200)

        # Cash order MUST remain pending with zero print jobs until owner confirms full cash received.
        self.assertEqual(cash_order["status"], "awaiting_payment")
        self.assertEqual(cash_order["payment_status"], "pending")
        self.assertEqual(self._job_count(cash_order["id"]), 0)
        st, tr_cash = self._call(customer, "GET", f"/api/public/shops/blue-print/orders/{cash_order['ticket']}", None, {"X-Tracking-Token": cash_tok})
        self.assertEqual(tr_cash["order"]["status"], "awaiting_payment")
        self.assertEqual(tr_cash["order"]["payment_status"], "pending")

        st, login_o = self._call(owner, "POST", "/api/auth/login", {"email": "owner@blue.test", "password": "owner long passphrase 1234"})
        self.assertEqual(st, 200)
        csrf = login_o["csrf_token"]

        # Payments endpoint lists pending_orders cleanly with claimed UPI first and pending Cash next.
        st, pay_list = self._call(owner, "GET", "/api/admin/payments")
        self.assertEqual(st, 200)
        pending = pay_list["pending_orders"]
        self.assertEqual([item["order_id"] for item in pending], [upi_order["id"], cash_order["id"]])
        self.assertEqual(pending[0]["customer_reference"], "411122223333")
        self.assertEqual(pending[1]["payment_method"], "counter")

        # Owner gets full cash and manually clicks Accept Cash & Print -> paid & dispatched to Canon L3110.
        st, accepted = self._call(
            owner, "POST", f"/api/admin/orders/{cash_order['id']}/counter-payment",
            {"method": "cash", "accept_and_print": True}, {"X-CSRF-Token": csrf},
        )
        self.assertEqual(st, 200)
        self.assertEqual(accepted["order"]["payment_status"], "paid")
        self.assertEqual(accepted["order"]["status"], "queued")
        with closing(db.connect()) as conn, db.atomic(conn):
            job = conn.execute("SELECT id, routing_reason, status FROM print_jobs WHERE shop_id = ? AND order_id = ?", (self.shop_id, cash_order["id"])).fetchone()
            pay = conn.execute("SELECT verified_by, method FROM payments WHERE shop_id = ? AND order_id = ?", (self.shop_id, cash_order["id"])).fetchone()
            claimed = claim_next_job(conn, authenticate_agent(conn, self.agent_token), shop_settings(conn, self.shop_id))
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "queued")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(claimed["printer"], "Canon L3110")
        self.assertEqual(pay["verified_by"], f"staff:{self.owner_id}")
        self.assertEqual(pay["method"], "cash")

    def test_migration_013_translates_cleanly_for_postgres(self):
        sql_text = (Path(__file__).resolve().parent.parent / "migrations" / "013_payment_verification.sql").read_text(encoding="utf-8")
        statements = [stmt.strip() for stmt in sql_text.split(";") if stmt.strip()]
        translated = [postgres.translate_schema(stmt) for stmt in statements]
        self.assertEqual(len(translated), 2)
        self.assertTrue(all("ALTER TABLE payments ADD COLUMN" in stmt for stmt in translated))
        with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tmp:
            conn = sqlite3.connect(tmp.name)
            try:
                conn.execute("CREATE TABLE payments (id TEXT PRIMARY KEY, status TEXT NOT NULL)")
                conn.executescript(sql_text)
                cols = {row[1] for row in conn.execute("PRAGMA table_info(payments)").fetchall()}
                self.assertTrue({"verified_by", "verification_note"}.issubset(cols))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
