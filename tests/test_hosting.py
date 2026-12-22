"""What a host without a lasting disk needs: files in pieces, shared limits, trial mode."""
import unittest
import uuid
from unittest.mock import patch

import app as server_app
import test_http_workflow as workflow
import test_onboarding as onboarding

from print_agent import agent as print_agent
from smarth_xerox import config
from smarth_xerox.db import connect

SHOP = onboarding.SHOP
PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n" + b"% padding\n" * 400 + b"%%EOF"


class HostingTests(unittest.TestCase):
    setUp = workflow.HttpWorkflowTests.setUp
    tearDown = workflow.HttpWorkflowTests.tearDown
    call = workflow.HttpWorkflowTests.call
    admin_headers = workflow.HttpWorkflowTests.admin_headers
    save = onboarding.OnboardingTests.save

    def draft(self, key):
        return {"X-Order-Draft": self.call("POST", SHOP + "/drafts", headers={"Idempotency-Key": key})[1]["token"]}

    def send_parts(self, headers, data, size=1500, skip=(), upload=None):
        upload = upload or str(uuid.uuid4())
        pieces = [data[start:start + size] for start in range(0, len(data), size)]
        for number, piece in enumerate(pieces):
            if number not in skip:
                status, body = self.call("POST", f"{SHOP}/documents/parts?upload={upload}&part={number}", headers=headers, raw=piece,
                                         content_type="application/octet-stream")
                self.assertEqual(status, 201, body)
        return {"upload_id": upload, "parts": len(pieces), "name": "big.pdf"}

    def held_parts(self):
        with connect() as conn:
            return conn.execute("SELECT count(*) FROM upload_parts").fetchone()[0]

    def test_a_file_sent_in_pieces_is_joined_checked_and_downloaded_in_pieces(self):
        self.assertEqual(self.save("pricing", onboarding.PRICES)[0], 200)
        headers = self.draft("pieces-0001")
        complete = self.send_parts(headers, PDF)
        self.assertGreater(complete["parts"], 2)
        self.assertEqual(self.call("POST", SHOP + "/documents", complete, self.draft("pieces-0002"))[0], 409)
        status, made = self.call("POST", SHOP + "/documents", complete, headers)
        self.assertEqual(status, 201, made)
        self.assertEqual((made["documents"][0]["size_bytes"], made["documents"][0]["page_count"]), (len(PDF), 1))
        self.assertEqual(self.held_parts(), 0)
        self.assertEqual(self.call("POST", SHOP + "/documents", complete, headers)[0], 409)

        document = made["documents"][0]["id"]
        status, replaced = self.call("POST", f"{SHOP}/documents/{document}/replace", self.send_parts(headers, PDF), headers)
        self.assertEqual(status, 200, replaced)
        status, order = self.call("POST", SHOP + "/orders", {"payment_method": "counter"}, {**headers, "Idempotency-Key": "pieces-order-1"})
        self.assertEqual(status, 201, order)
        with connect() as conn:
            row = conn.execute("SELECT id, order_id FROM documents WHERE order_id IS NOT NULL").fetchone()
        path, admin = f"/api/admin/orders/{row['order_id']}/documents/{row['id']}/original", self.admin_headers()
        joined = b""
        while len(joined) < len(PDF):
            status, piece = self.call("GET", path, headers={**admin, "Range": f"bytes={len(joined)}-{len(joined) + 1499}"})
            self.assertEqual(status, 206)
            self.assertLessEqual(len(piece), 1500)
            joined += piece
        self.assertEqual(joined, PDF)
        self.assertEqual(self.call("GET", path, headers=admin), (200, PDF))
        self.assertEqual(self.call("GET", path, headers={**admin, "Range": f"bytes={len(PDF)}-{len(PDF) + 5}"})[0], 416)
        with connect() as conn:
            opened = conn.execute("SELECT count(*) FROM audit_log WHERE action = 'document.accessed'").fetchone()[0]
        self.assertEqual(opened, 2)  # One download in pieces, one whole.

    def test_incomplete_foreign_and_oversized_pieces_are_refused(self):
        headers = self.draft("pieces-0003")
        missing = self.send_parts(headers, PDF, skip=(1,))
        self.assertEqual(self.call("POST", SHOP + "/documents", missing, headers)[0], 409)
        for change in ({"parts": "3"}, {"upload_id": 5}, {"name": None}):
            self.assertEqual(self.call("POST", SHOP + "/documents", {**missing, **change}, headers)[0], 400)
        self.send_parts(headers, b"x" * 100)
        self.assertEqual(self.held_parts(), 1)  # A new file replaces the abandoned pieces.
        for query in ("upload=nope&part=0", f"upload={uuid.uuid4()}&part=100", f"upload={uuid.uuid4()}"):
            self.assertEqual(self.call("POST", f"{SHOP}/documents/parts?{query}", headers=headers, raw=b"x")[0], 400)
        path = f"{SHOP}/documents/parts?upload={uuid.uuid4()}&part=0"
        self.assertEqual(self.call("POST", path, headers={"X-Order-Draft": "wrong"}, raw=b"x")[0], 401)
        with patch.object(config, "TRANSFER_CHUNK_BYTES", 50):
            self.assertEqual(self.call("POST", path, headers=headers, raw=b"x" * 51)[0], 413)
        fake = self.send_parts(headers, b"not a pdf at all")
        self.assertEqual(self.call("POST", SHOP + "/documents", fake, headers)[0], 422)

    def test_maintenance_runs_once_a_day_and_removes_only_expired_uploads(self):
        old, current = self.draft("pieces-0004"), self.draft("pieces-0005")
        self.send_parts(old, PDF)
        self.send_parts(current, PDF, size=5000)
        with connect() as conn:
            conn.execute("UPDATE drafts SET expires_at = '2020-01-01T00:00:00+00:00' WHERE id = "
                         "(SELECT draft_id FROM upload_parts GROUP BY draft_id HAVING count(*) > 1)")
        with patch("smarth_xerox.retention.cleanup_expired", wraps=__import__("smarth_xerox.retention").retention.cleanup_expired) as cleanup:
            for _ in range(2):
                self.assertEqual(self.call("GET", "/api/maintenance"), (200, {"status": "ok"}))
        self.assertEqual(cleanup.call_count, 1)
        self.assertEqual(self.held_parts(), 1)

    def test_trial_mode_is_marked_and_never_takes_online_payment(self):
        with patch.multiple(config, ENV="trial", PUBLIC_BASE_URL=self.base.replace("http:", "https:"), RAZORPAY_KEY_ID="rzp_live_x", RAZORPAY_KEY_SECRET="secret"):
            shop = self.call("GET", SHOP)[1]["shop"]
            self.assertTrue(shop["trial"])
            self.assertFalse(shop["online_payment_available"])
            self.assertIn(b"raft", self.call("GET", "/legal")[1])
            self.assertEqual(self.client.open(self.base + "/legal").headers["X-Robots-Tag"], "noindex")
        self.assertFalse(self.call("GET", SHOP)[1]["shop"]["trial"])

    def test_vercel_visitor_address_ignores_forged_headers(self):
        forged = {"X-Forwarded-For": "9.9.9.9", "X-Vercel-Forwarded-For": "203.0.113.7"}
        self.assertEqual(server_app.request_client_ip("127.0.0.1", forged), "127.0.0.1")
        with patch.object(config, "VERCEL", True):
            self.assertEqual(server_app.request_client_ip("10.0.0.1", forged), "203.0.113.7")

    def test_print_agent_joins_pieces_and_stops_on_a_short_answer(self):
        def reply(_config, _method, _path, max_bytes, start, progress):
            progress["total"] = len(PDF)
            return None, PDF[start:start + 1000]
        with patch.object(print_agent, "api_request", reply):
            self.assertEqual(print_agent.download_document({}, "job"), PDF)
        with patch.object(print_agent, "api_request", lambda *_a, progress, **_k: (progress.update(total=9), (None, b""))[1]):
            with self.assertRaises(RuntimeError):
                print_agent.download_document({}, "job")


if __name__ == "__main__":
    unittest.main()
