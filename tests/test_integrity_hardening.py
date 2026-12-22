"""Regression tests for fail-closed money, storage and print workflows."""
import hashlib
import hmac
import json
import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from print_agent import agent as local_agent
from smarth_xerox import config
from smarth_xerox.accounts import DEFAULT_SETTINGS, save_setting, setup_shop, shop_settings
from smarth_xerox.db import connect, migrate
from smarth_xerox.documents import add_document, document_path, validate_document
from smarth_xerox.orders import (QuoteChangedError, create_draft, create_order, find_draft, quote_draft,
                                 update_document_settings)
from smarth_xerox.payments import (PaymentGatewayError, create_razorpay_attempt, create_refund, mark_counter_paid,
                                  process_webhook)
from smarth_xerox.pricing import selected_page_count
from smarth_xerox.printing import (agent_document, agent_job_state, authenticate_agent, claim_next_job,
                                   create_pairing_code, create_print_jobs, owner_confirm_printed,
                                   pair_agent, report_job, resolve_unknown_submission, update_heartbeat)
from smarth_xerox.retention import cleanup_expired

PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF"
OLD = "2000-01-01T00:00:00+00:00"


class CoreIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        override = patch.multiple(config, STORAGE=root / "storage", ENV="development",
                                  RAZORPAY_KEY_ID="rzp_test_test", RAZORPAY_KEY_SECRET="test_secret",
                                  RAZORPAY_WEBHOOK_SECRET="test_hook")
        override.start()
        self.addCleanup(override.stop)
        self.database = root / "core.sqlite3"
        migrate(self.database)
        self.conn = connect(self.database)
        self.addCleanup(self.conn.close)
        self.shop_id, self.owner = setup_shop(self.conn, "Integrity Copy", "integrity-copy", "owner@example.test", "an unusually long password")
        self.shop = dict(self.conn.execute("SELECT * FROM shops WHERE id = ?", (self.shop_id,)).fetchone())
        current = self.settings()
        current["printing"].update(automatic_enabled=True, manual_approval=True)
        save_setting(self.conn, self.shop_id, "printing", current["printing"], self.owner, tuple(DEFAULT_SETTINGS))
        current["pricing"]["rates"]["A4"] = {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 125, "color_simplex_per_side": 1000, "color_duplex_per_sheet": 750}
        current["pricing"].update(minimum_order_paise=0, service_fee_paise=0, tax_rate_bps=0)
        save_setting(self.conn, self.shop_id, "pricing", current["pricing"], self.owner, tuple(DEFAULT_SETTINGS))
        self.n = 0

    def settings(self):
        return shop_settings(self.conn, self.shop_id)

    def draft(self, documents=1):
        self.n += 1
        draft, token = create_draft(self.conn, self.shop_id, "draft-key-%d" % self.n)
        docs = [add_document(self.conn, self.shop_id, draft["id"], f"file-{i}.pdf", PDF, self.settings())
                for i in range(documents)]
        return find_draft(self.conn, self.shop_id, token), token, docs

    def order(self, method="counter", documents=1, paid=False):
        draft, token, docs = self.draft(documents)
        quote = quote_draft(self.conn, self.shop_id, draft["id"], self.settings())
        order, _, _ = create_order(self.conn, self.shop, draft, token, "Name", "", method,
                                   "order-key-%d" % self.n, self.settings(), quote["total_paise"], quote["quote_revision"])
        if paid:
            mark_counter_paid(self.conn, self.shop_id, order["id"], self.owner)
        return order, token, docs

    def agent(self):
        code, _ = create_pairing_code(self.conn, self.shop_id, self.owner)
        paired = pair_agent(self.conn, code, "Fake printer")
        device = authenticate_agent(self.conn, paired["token"])
        update_heartbeat(self.conn, device, "1.0", [{"name": "printer", "status": "ready", "is_default": True}])
        return device, paired

    def test_quote_changed_rejected_and_pruned_draft_can_only_replay(self):
        draft, token, docs = self.draft()
        quote = quote_draft(self.conn, self.shop_id, draft["id"], self.settings())
        changed = self.settings()
        changed["pricing"]["rates"]["A4"]["bw_simplex_per_side"] = 300
        save_setting(self.conn, self.shop_id, "pricing", changed["pricing"], self.owner, tuple(DEFAULT_SETTINGS))
        with self.assertRaises(QuoteChangedError):
            create_order(self.conn, self.shop, draft, token, "Name", "", "counter", "checkout-key", changed,
                         quote["total_paise"], quote["quote_revision"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
        revised = quote_draft(self.conn, self.shop_id, draft["id"], changed)
        order, _, _ = create_order(self.conn, self.shop, draft, token, "Name", "", "counter", "checkout-key", changed,
                                   revised["total_paise"], revised["quote_revision"])
        self.conn.execute("DELETE FROM drafts WHERE id = ?", (draft["id"],))
        replay, _, repeated = create_order(self.conn, self.shop, draft, token, "Name", "", "counter", "checkout-key", changed,
                                           revised["total_paise"], revised["quote_revision"])
        self.assertTrue(repeated)
        self.assertEqual(replay["id"], order["id"])
        self.assertNotIn("request_hash", replay)
        with self.assertRaises(ValueError):
            create_order(self.conn, self.shop, draft, token, "Name", "", "counter", "another-key", changed,
                         revised["total_paise"], revised["quote_revision"])

    def test_production_unverifiable_pdf_needs_review(self):
        with patch.object(config, "ENV", "production"), patch("smarth_xerox.documents.shutil.which", return_value=None):
            parsed = validate_document(PDF, "fake.pdf", self.settings())
            self.assertIsNone(parsed[3])
            self.assertTrue(parsed[4])
        self.assertEqual(selected_page_count("1-7,3-9,10", 20), 10)
        with self.assertRaises(ValueError):
            selected_page_count("1-99999999999999999", None)

    def test_pdf_parser_has_scrubbed_environment(self):
        from types import SimpleNamespace
        from smarth_xerox.documents import _page_count
        def fake_run(args, **kwargs):
            self.assertNotIn("RAZORPAY_KEY_SECRET", kwargs["env"])
            self.assertNotIn("SMX_DATABASE", kwargs["env"])
            self.assertTrue(kwargs["env"]["HOME"].endswith(Path(args[1]).parent.name))
            kwargs["stdout"].write(b"Pages: 16\nEncrypted: no\n")
            return SimpleNamespace(returncode=0)
        with patch.dict(os.environ, {"RAZORPAY_KEY_SECRET": "synthetic-test-secret", "SMX_DATABASE": "synthetic-db"}), patch("smarth_xerox.documents.shutil.which",return_value="/usr/bin/pdfinfo"), patch("smarth_xerox.documents.subprocess.run",side_effect=fake_run):
            self.assertEqual(_page_count(PDF,"pdf"),16)

    def test_storage_blocks_cross_tenant_and_oversized_drafts(self):
        draft, token, docs = self.draft()
        with self.assertRaises(ValueError):
            document_path("../other-shop", docs[0]["_storage_name"])
        with patch.object(config, "MAX_DRAFT_BYTES", len(PDF)):
            with self.assertRaisesRegex(ValueError, "combined"):
                add_document(self.conn, self.shop_id, draft["id"], "extra.pdf", PDF, self.settings())
        with self.assertRaises(ValueError):
            update_document_settings(self.conn, self.shop_id, draft["id"], docs[0]["id"],
                                     {"page_selection": "1-9999999999999"}, self.settings())

    def test_razorpay_new_browser_key_reuses_provider_order_and_unknown_is_blocked(self):
        order, token, _ = self.order("razorpay")
        remote = {"id": "order_test_123", "amount": order["total_paise"], "currency": "INR"}
        with patch("smarth_xerox.payments._razorpay_request", return_value=remote) as provider:
            first = create_razorpay_attempt(self.conn, self.shop_id, order["id"], token, "attempt-key-1")
            second = create_razorpay_attempt(self.conn, self.shop_id, order["id"], token, "attempt-key-2")
            provider.assert_called_once()
            self.assertEqual(first, second)
        order2, token2, _ = self.order("razorpay")
        with patch("smarth_xerox.payments._razorpay_request", side_effect=PaymentGatewayError("network uncertain")) as provider:
            with self.assertRaises(PaymentGatewayError):
                create_razorpay_attempt(self.conn, self.shop_id, order2["id"], token2, "unknown-key-1")
            with self.assertRaises(PaymentGatewayError):
                create_razorpay_attempt(self.conn, self.shop_id, order2["id"], token2, "unknown-key-2")
            provider.assert_called_once()

    def test_concurrent_payment_reservation_blocks_second_provider_order(self):
        order, token, _ = self.order("razorpay")
        entered, release = threading.Event(), threading.Event()
        result, errors = [], []
        def remote(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise PaymentGatewayError("test timed out")
            return {"id": "order_race", "amount": order["total_paise"], "currency": "INR"}
        def worker():
            conn = connect(self.database)
            try:
                result.append(create_razorpay_attempt(conn, self.shop_id, order["id"], token, "race-first"))
            except Exception as exc:
                errors.append(exc)
            finally:
                conn.close()
        with patch("smarth_xerox.payments._razorpay_request", side_effect=remote) as provider:
            thread = threading.Thread(target=worker)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(PaymentGatewayError):
                    create_razorpay_attempt(self.conn, self.shop_id, order["id"], token, "race-second")
            finally:
                release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            self.assertEqual(len(result), 1)
            self.assertEqual(create_razorpay_attempt(self.conn, self.shop_id, order["id"], token, "race-second"), result[0])
            provider.assert_called_once()

    def test_late_webhook_capture_preserves_cancelled_and_received_time(self):
        order, token, _ = self.order("razorpay")
        with patch("smarth_xerox.payments._razorpay_request", return_value={
            "id": "order_webhook", "amount": order["total_paise"], "currency": "INR",
        }):
            create_razorpay_attempt(self.conn, self.shop_id, order["id"], token, "webhook-attempt")
        self.conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order["id"],))
        payload = {"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": "pay_webhook", "order_id": "order_webhook", "amount": order["total_paise"], "currency": "INR",
            "status": "captured",
        }}}}
        body = json.dumps(payload).encode()
        signature = hmac.new(config.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        process_webhook(self.conn, body, signature, "event-capture")
        saved = self.conn.execute("SELECT status,payment_status FROM orders WHERE id = ?", (order["id"],)).fetchone()
        self.assertEqual(tuple(saved), ("cancelled", "paid"))
        payment = self.conn.execute("SELECT status,paid_at FROM payments WHERE order_id = ?", (order["id"],)).fetchone()
        self.assertEqual(payment["status"], "captured")
        self.assertIsNotNone(payment["paid_at"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM print_jobs").fetchone()[0], 0)

    def test_print_cross_method_guard_and_unknown_resolution(self):
        order, _, _ = self.order(paid=True)
        job = create_print_jobs(self.conn, self.shop_id, order["id"], "automatic", self.owner, self.settings())[0]
        with self.assertRaisesRegex(ValueError, "another method"):
            create_print_jobs(self.conn, self.shop_id, order["id"], "manual", self.owner, self.settings(), True, True)
        device, paired = self.agent()
        claimed = claim_next_job(self.conn, device, self.settings())
        self.assertEqual(claimed["id"], job["id"])
        self.assertIsNotNone(agent_document(self.conn, device, job["id"]))
        report_job(self.conn, device, job["id"], "submission_started")
        with self.assertRaises(ValueError):
            report_job(self.conn, device, job["id"], "failed")
        resolve_unknown_submission(self.conn, self.shop_id, job["id"], "not_printed", self.owner)
        self.assertEqual(agent_job_state(self.conn, device, job["id"])["status"], "failed")
        manual = create_print_jobs(self.conn, self.shop_id, order["id"], "manual", self.owner, self.settings())[0]
        owner_confirm_printed(self.conn, self.shop_id, manual["id"], self.owner)
        self.assertEqual(self.conn.execute("SELECT status FROM orders WHERE id = ?", (order["id"],)).fetchone()[0], "completed")

    def test_full_refund_cancels_download_and_prevents_submission(self):
        order, _, _ = self.order(paid=True)
        job = create_print_jobs(self.conn, self.shop_id, order["id"], "automatic", self.owner, self.settings())[0]
        device, _ = self.agent()
        claim_next_job(self.conn, device, self.settings())
        agent_document(self.conn, device, job["id"])
        refund = create_refund(self.conn, self.shop_id, order["id"], order["total_paise"], "Cancelled order", "refund-full-1", self.owner)
        self.assertEqual(refund["status"], "processed")
        self.assertIsNotNone(refund["processed_at"])
        self.assertIsNone(agent_document(self.conn, device, job["id"]))
        with self.assertRaises(ValueError):
            report_job(self.conn, device, job["id"], "submission_started")
        self.assertEqual(self.conn.execute("SELECT status FROM print_jobs WHERE id = ?", (job["id"],)).fetchone()[0], "cancelled")

    def test_retry_does_not_reprint_completed_document(self):
        order, _, _ = self.order(documents=2, paid=True)
        jobs = create_print_jobs(self.conn, self.shop_id, order["id"], "manual", self.owner, self.settings())
        owner_confirm_printed(self.conn, self.shop_id, jobs[0]["id"], self.owner)
        from smarth_xerox.printing import manual_job_state
        manual_job_state(self.conn, self.shop_id, jobs[1]["id"], "failed", self.owner)
        with self.assertRaises(ValueError):
            create_print_jobs(self.conn, self.shop_id, order["id"], "manual", self.owner, self.settings())
        retry = create_print_jobs(self.conn, self.shop_id, order["id"], "manual", self.owner, self.settings(),
                                  retry_confirmed=True)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM print_jobs WHERE order_id = ?", (order["id"],)).fetchone()[0], 3)
        self.assertIn(jobs[0]["id"], {job["id"] for job in retry})

    def test_oversized_image_is_rejected_without_decompression(self):
        import struct
        data = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 100000, 100000)
        data += b"\x08\x02\x00\x00\x00" + b"\x00" * 4 + b"\x00\x00\x00\x00IEND\xaeB`\x82"
        with self.assertRaisesRegex(ValueError, "dimensions"):
            validate_document(data, "large.png", self.settings())

    def test_retention_expires_unpaid_order_but_keeps_unknown_payment(self):
        order, _, docs = self.order()
        online, token, online_docs = self.order("razorpay")
        with patch("smarth_xerox.payments._razorpay_request", side_effect=PaymentGatewayError("uncertain")):
            with self.assertRaises(PaymentGatewayError):
                create_razorpay_attempt(self.conn, self.shop_id, online["id"], token, "unknown-order")
        self.conn.execute("UPDATE orders SET updated_at = ?", (OLD,))
        self.conn.execute("UPDATE documents SET created_at = ?", (OLD,))
        self.assertEqual(cleanup_expired(self.conn)["expired_order_files"], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM orders WHERE id = ?", (order["id"],)).fetchone()[0], "cancelled")
        self.assertEqual(self.conn.execute("SELECT status FROM orders WHERE id = ?", (online["id"],)).fetchone()[0], "awaiting_payment")
        self.assertTrue(document_path(self.shop_id, online_docs[0]["_storage_name"]).is_file())


class AgentIntegrityTests(unittest.TestCase):
    def test_origin_validation_and_unknown_local_output_requires_owner(self):
        for insecure in ("http://external.example", "https://id@external.example", "https://external.example/path"):
            with self.assertRaises(ValueError):
                local_agent._require_safe_server(insecure)
        self.assertEqual(local_agent._require_safe_server("https://external.example/"), "https://external.example")
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SMX_AGENT_HOME": directory}):
            job_id = "a" * 36
            local_agent._store_report(job_id, "submitting")
            logger = logging.getLogger("test.agent")
            with patch.object(local_agent, "api_request", return_value=({"job": {"status": "submitting"}}, b"")):
                self.assertEqual(local_agent.flush_reports({}, logger), job_id)
            with patch.object(local_agent, "api_request", return_value=({"job": {"status": "completed"}}, b"")):
                self.assertIsNone(local_agent.flush_reports({}, logger))
                self.assertEqual(local_agent._read_ledger(), {})


if __name__ == "__main__":
    unittest.main()
