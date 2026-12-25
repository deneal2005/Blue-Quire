"""Caching, compression, shared previews, paging, logs: things that keep the app quick and visible."""
import gzip
import http.client
import io
import json
import logging
import threading
import unittest
from unittest.mock import patch

import brotli

import app as server_app
import test_hosting as hosting
import test_http_workflow as workflow
import test_onboarding as onboarding

from smarth_xerox import assets, config, layout
from smarth_xerox.db import connect
from smarth_xerox.http_app import Application, RecentPreviews
from smarth_xerox.telemetry import JsonLines, latency_report, route_name

SHOP = onboarding.SHOP


class SpeedTests(unittest.TestCase):
    setUp = workflow.HttpWorkflowTests.setUp
    tearDown = workflow.HttpWorkflowTests.tearDown
    call = workflow.HttpWorkflowTests.call
    admin_headers = workflow.HttpWorkflowTests.admin_headers
    save = onboarding.OnboardingTests.save
    draft = hosting.HostingTests.draft
    send_parts = hosting.HostingTests.send_parts

    def fetch(self, path, **headers):
        conn = http.client.HTTPConnection(self.base.split("//")[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", path, headers={name.replace("_", "-"): value for name, value in headers.items()})
        reply = conn.getresponse()
        return reply, reply.read()

    def test_files_are_versioned_cached_and_compressed(self):
        page, body = self.fetch("/")
        self.assertEqual(page.headers["Cache-Control"], "no-cache")
        script = body.decode().split('<script src="')[1].split('"')[0]
        self.assertRegex(script, r"^/static/app\.js\?v=[0-9a-f]{12}$")
        reply, plain = self.fetch(script)
        self.assertIn("immutable", reply.headers["Cache-Control"])
        self.assertNotIn("Content-Encoding", reply.headers)
        for encoding, expand in (("br", brotli.decompress), ("gzip", gzip.decompress)):
            reply, squeezed = self.fetch(script, Accept_Encoding=f"{encoding}, identity")
            self.assertEqual((reply.headers["Content-Encoding"], reply.headers["Vary"]), (encoding, "Accept-Encoding"))
            self.assertLess(len(squeezed), len(plain) / 3)
            self.assertEqual(expand(squeezed), plain)
        # A different version may come from another release, so it is not kept.
        self.assertEqual(self.fetch("/static/app.js?v=000000000000")[0].headers["Cache-Control"], "no-cache")
        for path, tag in ((script, reply.headers["ETag"]), ("/", page.headers["ETag"])):
            again, nothing = self.fetch(path, If_None_Match=tag)
            self.assertEqual((again.status, nothing), (304, b""))
        self.assertEqual(self.fetch("/static/../app.py")[0].status, 404)
        with patch.object(config, "VERCEL", True):
            self.assertNotIn("Content-Encoding", self.fetch(script, Accept_Encoding="br", Host=self.base.split("//")[1])[0].headers)
        self.assertEqual(assets.accepted_encoding("br;q=0, gzip;q=0.5"), "gzip")

    def test_private_answers_are_never_shared_and_sign_in_is_not_compressed(self):
        staff = {**self.admin_headers(), "Cookie": "; ".join(f"{item.name}={item.value}" for item in self.cookies)}
        reply, _ = self.fetch("/api/auth/me", Accept_Encoding="br", **staff)
        self.assertEqual((reply.status, reply.headers.get("Content-Encoding"), reply.headers["Cache-Control"]), (200, None, "no-store"))
        self.assertEqual(self.fetch("/api/admin/dashboard", **staff)[0].headers["Cache-Control"], "no-store")
        self.assertIn("s-maxage=5", self.fetch(SHOP)[0].headers["Cache-Control"])
        self.assertEqual(self.fetch("/api/public/shops/missing")[0].headers["Cache-Control"], "no-store")

    def test_live_check_works_without_the_database(self):
        with patch("smarth_xerox.http_app.connect", side_effect=AssertionError):
            self.assertEqual(self.call("GET", "/api/live"), (200, {"status": "ok"}))

    def test_previews_are_reused_only_while_nothing_changed(self):
        from pypdf import PdfWriter
        writer, data = PdfWriter(), io.BytesIO()
        for _ in range(2):
            writer.add_blank_page(595, 842)
        writer.write(data)
        self.assertEqual(self.save("pricing", onboarding.PRICES)[0], 200)
        headers = self.draft("preview-reuse")
        status, made = self.call("POST", SHOP + "/documents", self.send_parts(headers, data.getvalue()), headers)
        self.assertEqual(status, 201, made)
        path = f"{SHOP}/documents/{made['documents'][0]['id']}"
        with patch.object(layout, "render_document", return_value=(b"picture", 2)) as render:
            for _ in range(2):
                self.assertEqual(self.call("GET", path + "/preview?page=1", headers=headers), (200, b"picture"))
            self.assertEqual(render.call_count, 1)
            self.assertEqual(self.call("GET", path + "/preview?page=1", headers=self.draft("someone-else"))[0], 404)
            self.assertEqual(self.call("PATCH", path + "/settings", {"settings": {"copies": 3}}, headers)[0], 200)
            self.call("GET", path + "/preview?page=1", headers=headers)
            self.assertEqual(render.call_count, 1)
            self.assertEqual(self.call("PATCH", path + "/settings", {"settings": {"color": "color"}}, headers)[0], 200)
            self.call("GET", path + "/preview?page=1", headers=headers)
            self.call("GET", path + "/preview?page=2", headers=headers)
            self.assertEqual(render.call_count, 3)
            render.side_effect = layout.LayoutBusy("Busy.")
            self.assertEqual(self.call("PATCH", path + "/settings", {"settings": {"pages_per_sheet": 2}}, headers)[0], 200)
            self.assertEqual(self.call("GET", path + "/preview?page=1", headers=headers)[0], 503)

    def test_recent_previews_stay_within_their_size(self):
        recent = RecentPreviews(max_bytes=10)
        for name in "abc":
            recent.keep(name, (b"1234", 1))
        self.assertIsNone(recent.get("a"))
        self.assertEqual((recent.get("c"), recent.size), ((b"1234", 1), 8))

    def test_dashboard_counts_repeated_layouts_and_payments_have_pages(self):
        staff = self.admin_headers()
        layouts = [({"copies": 2, "sides": "double", "color": "bw", "pages_per_sheet": 1}, 5)] * 3 + [({"copies": 1, "sides": "single", "color": "color", "pages_per_sheet": 2}, 3)]
        with connect() as conn:
            shop = conn.execute("SELECT id FROM shops WHERE slug = ?", (SHOP.rsplit("/", 1)[1],)).fetchone()[0]
            for n, (settings, pages) in enumerate(layouts):
                at = f"2026-01-0{n + 1}T00:00:00+00:00"
                conn.execute("INSERT INTO orders(id, shop_id, ticket, tracking_token_hash, status, payment_method, subtotal_paise, tax_paise, total_paise, "
                             "pricing_snapshot_json, idempotency_key, request_hash, created_at, updated_at) VALUES (?, ?, ?, 'x', 'completed', 'counter', 1, 0, 1, '{}', ?, 'x', ?, ?)",
                             (f"o{n}", shop, f"T-{n}", f"o{n}", at, at))
                conn.execute("INSERT INTO documents(id, shop_id, order_id, original_name, storage_name, mime_type, size_bytes, page_count, settings_json, created_at) "
                             "VALUES (?, ?, ?, 'a.pdf', ?, 'application/pdf', 1, ?, ?, ?)", (f"d{n}", shop, f"o{n}", f"s{n}", pages, json.dumps(settings), at))
                conn.execute("INSERT INTO print_jobs(id, shop_id, order_id, document_id, method, status, dedupe_key, created_at, updated_at) "
                             "VALUES (?, ?, ?, ?, 'manual', 'completed', ?, ?, ?)", (f"j{n}", shop, f"o{n}", f"d{n}", f"j{n}", at, at))
                conn.execute("INSERT INTO payments(id, shop_id, order_id, provider, amount_paise, status, idempotency_key, created_at, updated_at) "
                             "VALUES (?, ?, ?, 'counter', 1, 'paid', ?, ?, ?)", (f"p{n}", shop, f"o{n}", f"p{n}", at, at))
        printed = self.call("GET", "/api/admin/dashboard", headers=staff)[1]["dashboard"]["printed"]
        self.assertEqual(printed, {"pages": 33, "bw_pages": 30, "color_pages": 3, "printed_sides": 32, "physical_sheets": 20})
        seen = []
        for offset in (0, 3):
            status, page = self.call("GET", f"/api/admin/payments?limit=3&offset={offset}", headers=staff)
            self.assertEqual((status, page["total"]), (200, 4))
            seen += [item["id"] for item in page["payments"]]
        self.assertEqual(seen, ["p3", "p2", "p1", "p0"])
        self.assertEqual(self.call("GET", "/api/admin/payments?limit=x", headers=staff)[0], 400)


class LogTests(unittest.TestCase):
    def test_log_lines_are_json_and_never_hold_names_or_secrets(self):
        self.assertEqual(route_name("/api/public/shops/my-shop/orders/T-00012/payment"), "api/public/shops/:id/orders/:id/payment")
        self.assertEqual((route_name("/track"), route_name("/static/app.js"), route_name("/x/secret")), ("page", "static", "other"))
        record = logging.LogRecord("copera.http", logging.INFO, "", 0, "request", (), None)
        record.fields = {"method": "GET", "route": "page", "status": 200, "duration_ms": 1.5}
        line = json.loads(JsonLines().format(record))
        self.assertEqual((line["level"], line["message"], line["duration_ms"]), ("INFO", "request", 1.5))

    def test_response_times_are_worked_out_from_log_lines(self):
        lines = [json.dumps({"method": "GET", "route": "page", "status": 500 if n == 100 else 200, "duration_ms": n}) for n in range(1, 101)]
        self.assertEqual(latency_report([*lines, "not a log line", "{}"]),
                         [{"route": "GET page", "requests": 100, "errors": 1, "p50": 50.0, "p95": 95.0, "p99": 99.0}])


if __name__ == "__main__":
    unittest.main()
