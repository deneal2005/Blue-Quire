import concurrent.futures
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
    owner_confirm_printed,
    pair_agent,
    report_job,
    shop_queue_snapshot,
    update_heartbeat,
)


def _sample_pdf(pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=300, height=400)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class QueueGeofenceAndScaleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = (
            config.DATABASE,
            config.STORAGE,
            config.PUBLIC_BASE_URL,
            config.ALLOW_LOCAL_PRINTER_SCAN,
            server_app.application,
        )
        config.DATABASE = Path(self.temp.name) / "queue_geo.sqlite3"
        config.STORAGE = Path(self.temp.name) / "private"
        config.ALLOW_LOCAL_PRINTER_SCAN = False
        CACHE.clear_local()
        db.migrate()
        with closing(db.connect()) as conn, db.atomic(conn):
            self.shop_id, self.owner_id = setup_shop(
                conn, "Campus Copy Hub", "campus-hub", "owner@campus.test", "owner long passphrase 1234",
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
            cfg["general"].update(cash_allowed=True, upi_id="campus@okicici")
            save_setting(conn, self.shop_id, "general", cfg["general"], self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg["printing"].update(
                mode="automatic",
                automatic_enabled=True,
                manual_approval=False,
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
            paired = pair_agent(conn, code, "Counter Host")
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

    def _call(self, client, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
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

    def _prepare_quote(self, client, *, name: str, color: str = "bw", idem: str = "ord-1"):
        with closing(db.connect()) as conn, db.atomic(conn):
            cfg = shop_settings(conn, self.shop_id)
            draft, token = create_draft(conn, self.shop_id, f"draft-{idem}")
            doc = add_document(conn, self.shop_id, draft["id"], f"{name}.pdf", _sample_pdf(2), cfg)
        st, patched = self._call(
            client,
            "PATCH",
            f"/api/public/shops/campus-hub/documents/{doc['id']}/settings",
            {"settings": {"color": color, "sides": "single", "copies": 1}},
            {"X-Order-Draft": token},
        )
        self.assertEqual(st, 200)
        return token, patched["quote"]

    def _submit_order(self, client, *, name: str, color: str = "bw", idem: str = "ord-1", customer_location=None):
        token, quote = self._prepare_quote(client, name=name, color=color, idem=idem)
        payload = {
            "customer_name": name,
            "customer_phone": "9876543210",
            "payment_method": "counter",
            "quote_revision": quote["quote_revision"],
            "accepted_total_paise": quote["total_paise"],
        }
        if customer_location is not None:
            payload["customer_location"] = customer_location
        return self._call(
            client,
            "POST",
            "/api/public/shops/campus-hub/orders",
            payload,
            {"X-Order-Draft": token, "Idempotency-Key": idem},
        )

    def test_busy_printer_serializes_queue_and_tracks_live_token_positions(self):
        customer = self._client()
        owner = self._client()
        st, login_o = self._call(owner, "POST", "/api/auth/login", {"email": "owner@campus.test", "password": "owner long passphrase 1234"})
        self.assertEqual(st, 200)
        csrf = login_o["csrf_token"]

        # Place 3 paid orders cleanly (2 B&W + 1 Color).
        st1, p1 = self._submit_order(customer, name="Cust1", color="bw", idem="ord-queue-1")
        st2, p2 = self._submit_order(customer, name="Cust2", color="bw", idem="ord-queue-2")
        st3, p3 = self._submit_order(customer, name="Cust3", color="color", idem="ord-queue-3")
        self.assertEqual((st1, st2, st3), (201, 201, 201))
        o1, tok1 = p1["order"], p1["tracking_token"]
        o2, tok2 = p2["order"], p2["tracking_token"]
        o3, tok3 = p3["order"], p3["tracking_token"]

        for oid in (o1["id"], o2["id"], o3["id"]):
            st, _ = self._call(owner, "POST", f"/api/admin/orders/{oid}/counter-payment", {"method": "cash", "accept_and_print": True}, {"X-CSRF-Token": csrf})
            self.assertEqual(st, 200)

        # Agent claims B&W Job 1 on Canon L3110 and submits it to OS spooler; Canon now physically prints.
        with closing(db.connect()) as conn, db.atomic(conn):
            cfg = shop_settings(conn, self.shop_id)
            agent = authenticate_agent(conn, self.agent_token)
            j1 = claim_next_job(conn, agent, cfg)
            self.assertEqual(j1["printer"], "Canon L3110")
            self.assertEqual(j1["ticket"], o1["ticket"])
            report_job(conn, agent, j1["id"], "submission_started")
            report_job(conn, agent, j1["id"], "submitted", "Spooling on Canon L3110", "C-10")
            # Report hardware status "Printing" on Canon L3110 while HP 540 Color stays Ready.
            update_heartbeat(conn, authenticate_agent(conn, self.agent_token), "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "status_detail": "Printing", "color": False, "paper_sizes": ["A4"]},
                {"name": "HP 540 Color", "status": "ready", "status_detail": "Ready", "color": True, "paper_sizes": ["A4"]},
            ])
            # Agent polls again: B&W Job 2 MUST WAIT while Canon L3110 is busy, so idle HP 540 Color claims Job 3!
            j_next = claim_next_job(conn, authenticate_agent(conn, self.agent_token), cfg)
            self.assertIsNotNone(j_next)
            self.assertEqual(j_next["printer"], "HP 540 Color")
            self.assertEqual(j_next["ticket"], o3["ticket"])
            report_job(conn, authenticate_agent(conn, self.agent_token), j_next["id"], "submission_started")
            report_job(conn, authenticate_agent(conn, self.agent_token), j_next["id"], "submitted", "Spooling on HP 540", "H-10")
            j2_row = conn.execute("SELECT status, routing_reason FROM print_jobs WHERE order_id = ?", (o2["id"],)).fetchone()
            self.assertEqual(j2_row["status"], "queued")
            self.assertIn("busy", j2_row["routing_reason"].lower())

        # Customer tracking on Order 2 shows exact token number, queue position #2, ahead ticket o1, and busy status!
        st, tr2 = self._call(customer, "GET", f"/api/public/shops/campus-hub/orders/{o2['ticket']}", None, {"X-Tracking-Token": tok2})
        self.assertEqual(st, 200)
        q2 = tr2["order"]["queue"]
        self.assertTrue(q2["in_queue"])
        self.assertEqual(q2["position"], 2)
        self.assertEqual(q2["ahead_count"], 1)
        self.assertIn(o1["ticket"], q2["ahead_tickets"])
        self.assertEqual(q2["currently_printing_ticket"], o1["ticket"])

        # Complete Job 1 and return Canon L3110 to Ready -> Order 2 moves cleanly to #1 and claims onto Canon L3110!
        with closing(db.connect()) as conn, db.atomic(conn):
            owner_confirm_printed(conn, self.shop_id, j1["id"], self.owner_id)
            update_heartbeat(conn, authenticate_agent(conn, self.agent_token), "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "status_detail": "Ready", "color": False, "paper_sizes": ["A4"]},
                {"name": "HP 540 Color", "status": "ready", "status_detail": "Ready", "color": True, "paper_sizes": ["A4"]},
            ])
        st, tr2_after = self._call(customer, "GET", f"/api/public/shops/campus-hub/orders/{o2['ticket']}", None, {"X-Tracking-Token": tok2})
        self.assertEqual(st, 200)
        self.assertEqual(tr2_after["order"]["queue"]["position"], 1)
        self.assertEqual(tr2_after["order"]["queue"]["ahead_count"], 0)

        with closing(db.connect()) as conn, db.atomic(conn):
            cfg = shop_settings(conn, self.shop_id)
            j2 = claim_next_job(conn, authenticate_agent(conn, self.agent_token), cfg)
            self.assertIsNotNone(j2)
            self.assertEqual(j2["ticket"], o2["ticket"])
            self.assertEqual(j2["printer"], "Canon L3110")

    def test_shop_radius_geofence_and_owner_away_toggle_plus_concurrent_reads(self):
        customer = self._client()
        owner = self._client()
        st, login_o = self._call(owner, "POST", "/api/auth/login", {"email": "owner@campus.test", "password": "owner long passphrase 1234"})
        self.assertEqual(st, 200)
        csrf = login_o["csrf_token"]

        # Cannot enable geofence without setting shop coordinates first (422 location_required).
        st, no_coord = self._call(owner, "POST", "/api/admin/geofence", {"enabled": True, "radius_meters": 100}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 422)
        self.assertEqual(no_coord["error"]["code"], "location_required")

        # Set shop counter GPS (28.613900, 77.209000) and lock orders within 100m.
        st, geo_on = self._call(owner, "POST", "/api/admin/geofence", {
            "enabled": True, "radius_meters": 100, "latitude": 28.613900, "longitude": 77.209000,
        }, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertTrue(geo_on["geofence"]["enabled"])
        self.assertTrue(geo_on["geofence"]["configured"])

        st, pub = self._call(customer, "GET", "/api/public/shops/campus-hub")
        self.assertEqual(st, 200)
        self.assertTrue(pub["shop"]["geofence"]["enabled"])
        self.assertEqual(pub["shop"]["geofence"]["radius_meters"], 100)
        self.assertNotIn("shop_latitude", pub["shop"]["geofence"])

        # Remote customer ~780m away in dorm room -> location-check fails & POST /orders fails 403 outside_shop_radius!
        far_loc = {"lat": 28.6200, "lng": 77.2130, "accuracy_m": 20}
        st, chk_far = self._call(customer, "POST", "/api/public/shops/campus-hub/location-check", far_loc)
        self.assertEqual(st, 200)
        self.assertFalse(chk_far["allowed"])
        self.assertGreater(chk_far["distance_meters"], 500)

        st_far, err_far = self._submit_order(customer, name="DormUser", idem="ord-geo-far", customer_location=far_loc)
        self.assertEqual(st_far, 403)
        self.assertEqual(err_far["error"]["code"], "outside_shop_radius")

        # Missing location fails 403 location_required!
        st_missing, err_missing = self._submit_order(customer, name="NoGPS", idem="ord-geo-nogps")
        self.assertEqual(st_missing, 403)
        self.assertEqual(err_missing["error"]["code"], "location_required")

        # Customer standing at counter ~25m away succeeds (201)!
        near_loc = {"lat": 28.61408, "lng": 77.20912, "accuracy_m": 12}
        st_chk_near, chk_near = self._call(customer, "POST", "/api/public/shops/campus-hub/location-check", near_loc)
        self.assertEqual(st_chk_near, 200)
        self.assertTrue(chk_near["allowed"])
        self.assertLessEqual(chk_near["distance_meters"], 50)
        st_near, near_res = self._submit_order(customer, name="CounterUser", idem="ord-geo-near", customer_location=near_loc)
        self.assertEqual(st_near, 201)
        self.assertIn("queue", near_res["order"])

        # Owner sees shop is slow and disables geofence to accept away orders -> far customer succeeds cleanly!
        st, geo_off = self._call(owner, "POST", "/api/admin/geofence", {"enabled": False}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertFalse(geo_off["geofence"]["enabled"])
        st_away, away_res = self._submit_order(customer, name="AwayAllowed", idem="ord-geo-away", customer_location=far_loc)
        self.assertEqual(st_away, 201)
        self.assertIn("ticket", away_res["order"])

        # High-concurrency read burst (16 concurrent clients) against public shop & queue status completes 100% 200 OK.
        def hit_shop(_i):
            c = self._client()
            return self._call(c, "GET", "/api/public/shops/campus-hub")[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(hit_shop, range(16)))
        self.assertEqual(statuses, [200] * 16)

    def test_migration_014_translates_cleanly_for_postgres(self):
        sql_text = (Path(__file__).resolve().parent.parent / "migrations" / "014_queue_and_geofence_perf.sql").read_text(encoding="utf-8")
        statements = [stmt.strip() for stmt in sql_text.split(";") if stmt.strip()]
        translated = [postgres.translate_schema(stmt) for stmt in statements]
        self.assertEqual(len(translated), 3)
        self.assertTrue(all("CREATE INDEX IF NOT EXISTS" in stmt for stmt in translated))
        with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tmp:
            conn = sqlite3.connect(tmp.name)
            try:
                conn.execute("CREATE TABLE orders (id TEXT, shop_id TEXT, status TEXT, created_at TEXT)")
                conn.execute("CREATE TABLE print_jobs (id TEXT, shop_id TEXT, target_printer TEXT, status TEXT, priority INTEGER, created_at TEXT)")
                conn.executescript(sql_text)
                idx_names = {row[1] for row in conn.execute("PRAGMA index_list(print_jobs)").fetchall()}
                self.assertIn("print_jobs_shop_printer_status_idx", idx_names)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
