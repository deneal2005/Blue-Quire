import http.cookiejar
import io
import json
import logging
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app as server_app
from pypdf import PdfWriter
from print_agent import agent as print_agent
from smarth_xerox import config, db, postgres
from smarth_xerox.accounts import DEFAULT_SETTINGS, save_setting, setup_shop, shop_settings
from smarth_xerox.cache import CACHE
from smarth_xerox.documents import add_document
from smarth_xerox.orders import create_draft, create_order, find_draft
from smarth_xerox.payments import mark_counter_paid
from smarth_xerox.printing import (
    add_shop_printer,
    authenticate_agent,
    claim_next_job,
    create_pairing_code,
    create_print_jobs,
    delete_shop_printer,
    pair_agent,
    report_job,
    select_printer_for_job,
    update_heartbeat,
    update_shop_printer,
)


def _sample_pdf(pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=300, height=400)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class DriverDiscoveryParserTests(unittest.TestCase):
    def test_cups_lpoptions_distinguishes_grayscale_mono_vs_color_value(self):
        # Keys on the left of ':' can mention "Color" even when the active value is *Grayscale.
        canon_lpoptions = (
            "PageSize/Media Size: *A4 Letter Legal\n"
            "ColorModel/Color Mode: *Grayscale\n"
            "Duplex/Double-Sided Printing: *None\n"
        )
        parsed_canon = print_agent._parse_cups_lpoptions(canon_lpoptions)
        self.assertFalse(parsed_canon["color"])
        self.assertFalse(parsed_canon["duplex"])
        self.assertEqual(parsed_canon["paper_sizes"], ["A4", "LEGAL", "LETTER"])
        self.assertEqual(
            print_agent._recommended_role("Canon_L3110_Series", "Canon G3010", parsed_canon["color"]),
            "bw",
        )

        hp_lpoptions = (
            "PageSize/Media Size: Letter *A4 A3\n"
            "ColorModel/Color Mode: *RGB Grayscale CMYK\n"
            "Duplex/2-Sided Printing: None *DuplexNoTumble DuplexTumble\n"
        )
        parsed_hp = print_agent._parse_cups_lpoptions(hp_lpoptions)
        self.assertTrue(parsed_hp["color"])
        self.assertTrue(parsed_hp["duplex"])
        self.assertEqual(parsed_hp["paper_sizes"], ["A3", "A4", "LETTER"])
        self.assertEqual(
            print_agent._recommended_role("HP_Smart_Tank_540", "HP Smart Tank 540 Series", parsed_hp["color"]),
            "color",
        )

    def test_windows_printer_parser_and_test_pdf_generation(self):
        entries = [
            {
                "name": "Canon L3110 Series",
                "driver_name": "Canon G3010 Series Mono",
                "is_default": True,
                "status": "Normal",
                "color": False,
                "duplex": False,
                "paper_sizes": ["A4"],
            },
            {
                "name": "HP Smart Tank 540",
                "driver_name": "HP Smart Tank 540 PCL-3",
                "is_default": False,
                "status": "Normal",
                "color": True,
                "duplex": True,
                "paper_sizes": ["A4", "Letter"],
            },
        ]
        parsed = print_agent._parse_windows_printers(entries)
        self.assertEqual(len(parsed), 2)
        self.assertFalse(parsed[0]["color"])
        self.assertFalse(parsed[0]["duplex"])
        self.assertEqual(parsed[0]["recommended_role"], "bw")
        self.assertTrue(parsed[1]["color"])
        self.assertTrue(parsed[1]["duplex"])
        self.assertEqual(parsed[1]["recommended_role"], "color")
        self.assertEqual(parsed[1]["paper_sizes"], ["A4", "LETTER"])

        bw_pdf = print_agent.make_test_pdf(color=False, printer_name="Canon L3110")
        color_pdf = print_agent.make_test_pdf(color=True, printer_name="HP 540")
        self.assertTrue(bw_pdf.startswith(b"%PDF-"))
        self.assertTrue(color_pdf.startswith(b"%PDF-"))
        self.assertIn(b"Blue Quire B&W Print Agent Test", bw_pdf)
        self.assertIn(b"Blue Quire Color Printer Test", color_pdf)
        self.assertIn(b"HP 540", color_pdf)

    def test_discover_printers_linux_cups_parses_drivers_and_status(self):
        def fake_run(cmd, **_kwargs):
            if cmd[:2] == ["lpstat", "-d"]:
                return SimpleNamespace(returncode=0, stdout="system default destination: Canon L3110\n")
            if cmd[:2] == ["lpstat", "-p"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout="printer Canon_L3110 is idle. enabled since ...\nprinter HP_540 now printing.\n",
                )
            if cmd[:2] == ["lpstat", "-v"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout="device for Canon_L3110: usb://Canon/L3110\ndevice for HP_540: usb://HP/540\n",
                )
            if cmd[:2] == ["lpoptions", "-p"] and cmd[2] == "Canon_L3110":
                return SimpleNamespace(returncode=0, stdout="ColorModel/Color Mode: *Grayscale\nPageSize: *A4\n")
            if cmd[:2] == ["lpoptions", "-p"] and cmd[2] == "HP_540":
                return SimpleNamespace(returncode=0, stdout="ColorModel/Color Mode: *RGB Grayscale\nPageSize: *A4 A3\n")
            return SimpleNamespace(returncode=1, stdout="")

        with patch.object(print_agent.platform, "system", return_value="Linux"), \
                patch.object(print_agent.shutil, "which", return_value="/usr/bin/lpstat"):
            printers = print_agent.discover_printers(runner=fake_run)
        by_name = {p["name"]: p for p in printers}
        self.assertIn("Canon_L3110", by_name)
        self.assertIn("HP_540", by_name)
        self.assertFalse(by_name["Canon_L3110"]["color"])
        self.assertEqual(by_name["Canon_L3110"]["recommended_role"], "bw")
        self.assertTrue(by_name["HP_540"]["color"])
        self.assertEqual(by_name["HP_540"]["recommended_role"], "color")

    def test_cups_and_windows_hardware_fault_detection(self):
        def fake_cups(cmd, **_kwargs):
            if cmd[:2] == ["lpstat", "-p"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=(
                        "printer Canon_L3110 is idle. enabled since ...\n"
                        "printer HP_540 is idle. enabled since ...\n"
                        "printer Brother_Jam is disabled since ...\n"
                    ),
                )
            if cmd[:2] == ["lpstat", "-v"]:
                return SimpleNamespace(returncode=0, stdout="")
            if cmd[:3] == ["lpstat", "-l", "-p"]:
                target = cmd[3]
                if target == "Canon_L3110":
                    return SimpleNamespace(returncode=0, stdout="Description: Canon\n\tAlerts: media-empty-error\n")
                if target == "HP_540":
                    return SimpleNamespace(returncode=0, stdout="Description: HP\n\tAlerts: toner-low-warning\n")
                return SimpleNamespace(returncode=0, stdout="Description: Brother\n\tAlerts: media-jam-error\n")
            if cmd[:2] == ["lpoptions", "-p"]:
                return SimpleNamespace(returncode=0, stdout="PageSize: *A4\n")
            return SimpleNamespace(returncode=1, stdout="")

        with patch.object(print_agent.os, "name", "posix"), \
                patch.object(print_agent.shutil, "which", return_value="/usr/bin/lpstat"):
            cups_printers = {p["name"]: p for p in print_agent.discover_printers(runner=fake_cups)}
        self.assertEqual(cups_printers["Canon_L3110"]["status"], "out_of_paper")
        self.assertEqual(cups_printers["Brother_Jam"]["status"], "paper_jam")
        self.assertEqual(cups_printers["HP_540"]["status"], "ready")
        self.assertIn("low toner", cups_printers["HP_540"]["status_detail"].lower())

        win_parsed = {
            p["name"]: p for p in print_agent._parse_windows_printers([
                {"name": "Canon L3110", "status": "Normal", "error_state": 4},
                {"name": "HP 540", "status": "Normal", "work_offline": True},
                {"name": "Brother Backup", "status": "PaperJam", "error_state": 8},
                {"name": "Xerox Fast", "status": "Printing", "error_state": 0},
            ])
        }
        self.assertEqual(win_parsed["Canon L3110"]["status"], "out_of_paper")
        self.assertEqual(win_parsed["HP 540"]["status"], "offline")
        self.assertEqual(win_parsed["Brother Backup"]["status"], "paper_jam")
        self.assertEqual(win_parsed["Xerox Fast"]["status"], "ready")


class PrinterSelectionAndClaimTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "printers.sqlite3"
        self.old_storage = config.STORAGE
        self.old_scan = config.ALLOW_LOCAL_PRINTER_SCAN
        config.STORAGE = Path(self.temp.name) / "private"
        config.ALLOW_LOCAL_PRINTER_SCAN = False
        db.migrate(self.db_path)
        self.conn = db.connect(self.db_path)
        with self.conn:
            self.shop_id, self.owner_id = setup_shop(
                self.conn, "Color & Ink Shop", "color-ink-shop", "owner@ink.test", "printer automation test pass 1",
            )
            save_setting(self.conn, self.shop_id, "pricing", {
                "rates": {
                    "A4": {
                        "bw_simplex_per_side": 200,
                        "bw_duplex_per_sheet": 300,
                        "color_simplex_per_side": 1000,
                        "color_duplex_per_sheet": 1800,
                    },
                },
                "minimum_order_paise": 0,
                "service_fee_paise": 0,
                "tax_rate_bps": 0,
                "binding_per_copy_paise": 0,
                "stapling_per_copy_paise": 0,
            }, self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg = shop_settings(self.conn, self.shop_id)
            cfg["printing"].update(mode="automatic", automatic_enabled=True, manual_approval=False,
                                   approve_color=False, approve_large_jobs=False)
            save_setting(self.conn, self.shop_id, "printing", cfg["printing"], self.owner_id, tuple(DEFAULT_SETTINGS))
            code, _ = create_pairing_code(self.conn, self.shop_id, self.owner_id)
            paired = pair_agent(self.conn, code, "Counter PC")
            self.agent_token = paired["token"]
            agent = authenticate_agent(self.conn, self.agent_token)
            update_heartbeat(self.conn, agent, "1.1.0", [
                {
                    "name": "Canon L3110",
                    "status": "ready",
                    "is_default": True,
                    "color": False,
                    "duplex": False,
                    "paper_sizes": ["A4"],
                    "driver_name": "Canon L3110 Mono",
                },
                {
                    "name": "HP540",
                    "status": "ready",
                    "is_default": False,
                    "color": True,
                    "duplex": True,
                    "paper_sizes": ["A4", "A3"],
                    "driver_name": "HP Smart Tank 540",
                },
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)

    def tearDown(self):
        self.conn.close()
        config.STORAGE = self.old_storage
        config.ALLOW_LOCAL_PRINTER_SCAN = self.old_scan
        self.temp.cleanup()

    def _create_paid_order_and_jobs(self, items_spec, auto_expected=True):
        with self.conn:
            shop = dict(self.conn.execute("SELECT * FROM shops WHERE id = ?", (self.shop_id,)).fetchone())
            cfg = shop_settings(self.conn, self.shop_id)
            draft, token = create_draft(self.conn, self.shop_id, f"draft-{len(items_spec)}-{id(items_spec)}")
            for idx, (fname, color) in enumerate(items_spec):
                doc = add_document(self.conn, self.shop_id, draft["id"], fname, _sample_pdf(2), cfg)
                self.conn.execute(
                    "UPDATE documents SET settings_json = ? WHERE id = ?",
                    (json.dumps({"copies": 1, "color": color, "sides": "single", "paper_size": "A4", "orientation": "auto", "page_selection": "all"}), doc["id"]),
                )
            current_draft = find_draft(self.conn, self.shop_id, token)
            order, _, _ = create_order(self.conn, shop, current_draft, token, "Ravi", "9876543210", "counter", f"ord-{id(items_spec)}", cfg)
            paid = mark_counter_paid(self.conn, self.shop_id, order["id"], self.owner_id)
        if auto_expected:
            self.assertEqual(paid["status"], "queued")
        return order

    def test_auto_selects_by_connected_drivers_before_explicit_rules(self):
        # Shop has no explicit profiles yet; driver properties should auto-route Color -> HP540 and B&W -> Canon L3110.
        order = self._create_paid_order_and_jobs([("bw_notes.pdf", "bw"), ("color_brochure.pdf", "color")])
        cfg = shop_settings(self.conn, self.shop_id)

        claimed_by_file = {}
        with self.conn:
            job1 = claim_next_job(self.conn, self.agent, cfg)
            claimed_by_file[job1["name"]] = job1["printer"]
            report_job(self.conn, self.agent, job1["id"], "submission_started")
            report_job(self.conn, self.agent, job1["id"], "submitted", "Queued job 1", "JOB-1")

            job2 = claim_next_job(self.conn, self.agent, cfg)
            claimed_by_file[job2["name"]] = job2["printer"]
            self.assertNotEqual(job1["id"], job2["id"])

        self.assertEqual(claimed_by_file, {"bw_notes.pdf": "Canon L3110", "color_brochure.pdf": "HP540"})

        rows = {
            r["original_name"]: r["target_printer"]
            for r in self.conn.execute(
                "SELECT d.original_name, j.target_printer FROM print_jobs j JOIN documents d ON d.id = j.document_id WHERE j.order_id = ?",
                (order["id"],),
            )
        }
        self.assertEqual(rows, {"bw_notes.pdf": "Canon L3110", "color_brochure.pdf": "HP540"})

    def test_configured_profiles_offline_head_of_line_bypass_and_ink_protection(self):
        with self.conn:
            add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "Canon L3110", "display_name": "Counter B&W", "role": "bw", "color": False, "is_default": True,
            })
            add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "HP540", "display_name": "Color Tank", "role": "color", "color": True, "duplex": True, "is_default": True,
            })

        # Take HP540 offline; keep Canon L3110 ready.
        with self.conn:
            update_heartbeat(self.conn, self.agent, "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "is_default": True, "color": False, "duplex": False, "paper_sizes": ["A4"]},
                {"name": "HP540", "status": "offline", "is_default": False, "color": True, "duplex": True, "paper_sizes": ["A4", "A3"]},
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)
        order = self._create_paid_order_and_jobs([("urgent_poster.pdf", "color"), ("invoice.pdf", "bw")])
        cfg = shop_settings(self.conn, self.shop_id)

        # Even with higher priority on the Color job, Canon L3110 must NOT run color, and the offline HP540
        # must NOT block the B&W job behind it in the queue!
        with self.conn:
            color_job_id = self.conn.execute(
                "SELECT j.id FROM print_jobs j JOIN documents d ON d.id = j.document_id WHERE j.order_id = ? AND d.original_name = 'urgent_poster.pdf'",
                (order["id"],),
            ).fetchone()[0]
            self.conn.execute("UPDATE print_jobs SET priority = 50 WHERE id = ?", (color_job_id,))
            claimed = claim_next_job(self.conn, self.agent, cfg)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["name"], "invoice.pdf")
        self.assertEqual(claimed["printer"], "Canon L3110")

        # Complete/mark submitted the B&W job, then verify Color job still waits while HP540 is offline.
        with self.conn:
            report_job(self.conn, self.agent, claimed["id"], "submission_started")
            report_job(self.conn, self.agent, claimed["id"], "submitted", "CUPS ok", "C-1")
            waiting = claim_next_job(self.conn, self.agent, cfg)
        self.assertIsNone(waiting)

        # Flip scenario: HP540 ready, Canon L3110 offline -> B&W job must NOT waste HP540 color ink!
        with self.conn:
            update_heartbeat(self.conn, self.agent, "1.1.0", [
                {"name": "Canon L3110", "status": "offline", "is_default": True, "color": False, "duplex": False, "paper_sizes": ["A4"]},
                {"name": "HP540", "status": "ready", "is_default": False, "color": True, "duplex": True, "paper_sizes": ["A4", "A3"]},
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)
        cfg = shop_settings(self.conn, self.shop_id)
        with self.conn:
            # First the waiting Color job runs on HP540:
            claimed_color = claim_next_job(self.conn, self.agent, cfg)
            self.assertEqual(claimed_color["printer"], "HP540")
            report_job(self.conn, self.agent, claimed_color["id"], "submission_started")
            report_job(self.conn, self.agent, claimed_color["id"], "submitted", "HP ok", "H-1")
            # Now queue a B&W job -> waits safely instead of routing to color-only HP540
            self._create_paid_order_and_jobs([("mono_notes.pdf", "bw")])
            self.assertIsNone(claim_next_job(self.conn, self.agent, cfg))

    def test_crud_and_capability_mismatch_failure(self):
        with self.conn:
            canon = add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "Canon L3110", "display_name": "Mono Desk", "role": "bw", "color": False,
            })
            updated = update_shop_printer(self.conn, self.shop_id, self.owner_id, canon["id"], {
                "display_name": "Canon Counter B&W", "duplex": True,
            })
            self.assertEqual(updated["display_name"], "Canon Counter B&W")
            self.assertTrue(updated["duplex"])
            # Update agent to only have mono printer Canon L3110
            update_heartbeat(self.conn, self.agent, "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "is_default": True, "color": False, "duplex": True, "paper_sizes": ["A4"]},
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)
        cfg = shop_settings(self.conn, self.shop_id)
        matched, reason, is_hard = select_printer_for_job(cfg, [{"name": "Canon L3110", "status": "ready", "color": False, "paper_sizes": ["A4"]}], {"color": "color", "paper_size": "A4", "sides": "single"})
        self.assertIsNone(matched)
        self.assertTrue(is_hard)
        self.assertIn("b&w", reason.lower())

        with self.conn:
            order = self._create_paid_order_and_jobs([("color_only.pdf", "color")])
            self.assertIsNone(claim_next_job(self.conn, self.agent, cfg))
            job_row = self.conn.execute("SELECT status, error_message FROM print_jobs WHERE order_id = ?", (order["id"],)).fetchone()
            self.assertEqual(job_row["status"], "failed")
            self.assertIn("b&w", job_row["error_message"].lower())
            removed = delete_shop_printer(self.conn, self.shop_id, self.owner_id, canon["id"])
            self.assertEqual(removed["name"], "Canon L3110")
            self.assertEqual(shop_settings(self.conn, self.shop_id)["printing"]["printers"], [])

    def test_out_of_paper_preflight_requeue_failover_and_auto_resume(self):
        with self.conn:
            add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "Canon L3110", "display_name": "Main B&W", "role": "bw", "color": False, "is_default": True,
            })
            add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "HP540", "display_name": "Color Tank", "role": "color", "color": True, "duplex": True,
            })
        order = self._create_paid_order_and_jobs([("lecture.pdf", "bw")])

        # 1. Agent claims while Canon L3110 looks ready, then pre-flight detects sudden out_of_paper right before spooling.
        with self.conn:
            claimed = claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id))
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["printer"], "Canon L3110")

        posted = []
        def fake_api(_cfg, method, path, payload=None, **_kw):
            posted.append((method, path, payload))
            if path.endswith("/heartbeat"):
                with self.conn:
                    update_heartbeat(self.conn, self.agent, "1.1.0", payload["printers"], payload.get("active_job_id"), payload.get("last_error"))
                return {"received": True}, b""
            if path.endswith("/report"):
                with self.conn:
                    res = report_job(self.conn, self.agent, claimed["id"], payload["state"], payload.get("detail", ""), payload.get("spooler_job_id"))
                return {"job": {"id": res["id"], "status": res["status"]}}, b""
            raise AssertionError(f"Unexpected call: {method} {path}")

        with tempfile.TemporaryDirectory() as agent_home, patch.dict(os.environ, {"SMX_AGENT_HOME": agent_home}), \
                patch.object(print_agent, "_verify_spooler_ready", return_value=None), \
                patch.object(print_agent, "download_document", return_value=_sample_pdf(2)), \
                patch.object(print_agent, "discover_printers", return_value=[
                    {"name": "Canon L3110", "status": "out_of_paper", "status_detail": "Out of paper — reload tray", "color": False},
                    {"name": "HP540", "status": "ready", "status_detail": "Ready", "color": True},
                ]), \
                patch.object(print_agent, "print_document", side_effect=AssertionError("Must not call spooler when out of paper")), \
                patch.object(print_agent, "api_request", side_effect=fake_api):
            result = print_agent.process_job({"server_url": "http://127.0.0.1:8080", "token": "t"}, claimed, logging.getLogger("test"))
        self.assertIsNone(result)
        self.assertFalse(any(p[2].get("state") == "submission_started" for p in posted if p[1].endswith("/report")))

        # Job is safely back in queued with attempt preserved and no target_printer lock; owner alerted once.
        job_row = self.conn.execute("SELECT status, target_printer, pinned_printer, attempts, routing_reason FROM print_jobs WHERE order_id = ?", (order["id"],)).fetchone()
        self.assertEqual(job_row["status"], "queued")
        self.assertIsNone(job_row["target_printer"])
        self.assertIsNone(job_row["pinned_printer"])
        self.assertEqual(job_row["attempts"], 0)
        self.assertIn("out of paper", job_row["routing_reason"].lower())
        alert_count = self.conn.execute("SELECT count(*) FROM notifications WHERE shop_id = ? AND title LIKE 'Printer attention:%'", (self.shop_id,)).fetchone()[0]
        self.assertEqual(alert_count, 1)

        # Clear retry_after to simulate next poll: without fallback_to_color_on_bw_outage, waits safely.
        self.conn.execute("UPDATE print_jobs SET retry_after = NULL WHERE order_id = ?", (order["id"],))
        self.agent = authenticate_agent(self.conn, self.agent_token)
        self.assertIsNone(claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id)))

        # Paper reloaded -> auto-resumes with zero human action!
        with self.conn:
            update_heartbeat(self.conn, self.agent, "1.1.0", [
                {"name": "Canon L3110", "status": "ready", "status_detail": "Ready", "color": False, "paper_sizes": ["A4"]},
                {"name": "HP540", "status": "ready", "status_detail": "Ready", "color": True, "paper_sizes": ["A4"]},
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)
        resumed = claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id))
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed["printer"], "Canon L3110")

        # Optional Color failover when paper runs out again cleanly falls back to HP540 in grayscale!
        with self.conn:
            report_job(self.conn, self.agent, resumed["id"], "requeue", "Waiting: Canon L3110 — Out of paper")
            self.conn.execute("UPDATE print_jobs SET retry_after = NULL WHERE id = ?", (resumed["id"],))
            cfg = shop_settings(self.conn, self.shop_id)
            cfg["printing"]["fallback_to_color_on_bw_outage"] = True
            save_setting(self.conn, self.shop_id, "printing", cfg["printing"], self.owner_id, tuple(DEFAULT_SETTINGS))
            update_heartbeat(self.conn, self.agent, "1.1.0", [
                {"name": "Canon L3110", "status": "out_of_paper", "status_detail": "Out of paper — reload tray", "color": False},
                {"name": "HP540", "status": "ready", "status_detail": "Ready", "color": True, "paper_sizes": ["A4"]},
            ])
        self.agent = authenticate_agent(self.conn, self.agent_token)
        failover = claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id))
        self.assertIsNotNone(failover)
        self.assertEqual(failover["printer"], "HP540")
        self.assertIn("Failover grayscale", failover["routing_reason"])

    def test_stale_claim_auto_requeues_and_unattended_auto_completes_non_binding(self):
        with self.conn:
            add_shop_printer(self.conn, self.shop_id, self.owner_id, {
                "name": "Canon L3110", "display_name": "Main B&W", "role": "bw", "color": False, "is_default": True,
            })
            cfg = shop_settings(self.conn, self.shop_id)
            cfg["printing"]["auto_complete_unattended"] = True
            save_setting(self.conn, self.shop_id, "printing", cfg["printing"], self.owner_id, tuple(DEFAULT_SETTINGS))
        order = self._create_paid_order_and_jobs([("auto_notes.pdf", "bw")])
        with self.conn:
            claimed = claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id))
            old_ts = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat(timespec="seconds")
            self.conn.execute("UPDATE print_jobs SET status = 'downloading', updated_at = ? WHERE id = ?", (old_ts, claimed["id"]))
            # Agent restarted cleanly: claim_next_job auto-requeues stale unsubmitted download cleanly!
            self.agent = authenticate_agent(self.conn, self.agent_token)
            self.assertIsNone(claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id)))
            requeued = self.conn.execute("SELECT status, retry_after FROM print_jobs WHERE id = ?", (claimed["id"],)).fetchone()
            self.assertEqual(requeued["status"], "queued")
            self.conn.execute("UPDATE print_jobs SET retry_after = NULL WHERE id = ?", (claimed["id"],))
            self.agent = authenticate_agent(self.conn, self.agent_token)
            reclaimed = claim_next_job(self.conn, self.agent, shop_settings(self.conn, self.shop_id))
            report_job(self.conn, self.agent, reclaimed["id"], "submission_started")
            done = report_job(self.conn, self.agent, reclaimed["id"], "submitted", "CUPS ok", "C-99")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(self.conn.execute("SELECT status FROM orders WHERE id = ?", (order["id"],)).fetchone()[0], "ready_for_collection")

        # Binding job must NEVER auto-complete cleanly before physical binding confirmation.
        with self.conn:
            shop = dict(self.conn.execute("SELECT * FROM shops WHERE id = ?", (self.shop_id,)).fetchone())
            cfg = shop_settings(self.conn, self.shop_id)
            cfg["general"]["enabled_add_ons"] = ["binding"]
            save_setting(self.conn, self.shop_id, "general", cfg["general"], self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg = shop_settings(self.conn, self.shop_id)
            draft, tok = create_draft(self.conn, self.shop_id, "bind-draft")
            doc = add_document(self.conn, self.shop_id, draft["id"], "book.pdf", _sample_pdf(2), cfg)
            self.conn.execute("UPDATE documents SET settings_json = ? WHERE id = ?",
                              (json.dumps({"copies": 1, "color": "bw", "sides": "single", "paper_size": "A4", "orientation": "auto", "page_selection": "all", "add_ons": ["binding"]}), doc["id"]))
            b_order, _, _ = create_order(self.conn, shop, find_draft(self.conn, self.shop_id, tok), tok, "Neha", "9876543210", "counter", "ord-bind", cfg)
            mark_counter_paid(self.conn, self.shop_id, b_order["id"], self.owner_id)
            self.agent = authenticate_agent(self.conn, self.agent_token)
            b_claimed = claim_next_job(self.conn, self.agent, cfg)
            report_job(self.conn, self.agent, b_claimed["id"], "submission_started")
            b_sub = report_job(self.conn, self.agent, b_claimed["id"], "submitted", "CUPS ok", "C-100")
        self.assertEqual(b_sub["status"], "submitted")
        self.assertEqual(self.conn.execute("SELECT status FROM orders WHERE id = ?", (b_order["id"],)).fetchone()[0], "printing")


class PrinterHttpAndMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = (
            config.DATABASE,
            config.STORAGE,
            config.PUBLIC_BASE_URL,
            config.ALLOW_LOCAL_PRINTER_SCAN,
            server_app.application,
        )
        config.DATABASE = Path(self.temp.name) / "http_printers.sqlite3"
        config.STORAGE = Path(self.temp.name) / "private"
        config.ALLOW_LOCAL_PRINTER_SCAN = False
        CACHE.clear_local()
        db.migrate()
        with closing(db.connect()) as conn, db.atomic(conn):
            self.shop_id, self.owner_id = setup_shop(
                conn, "Quick Print Studio", "quick-print", "owner@quick.test", "quick print long passphrase 123",
            )
            save_setting(conn, self.shop_id, "pricing", {
                "rates": {"A4": {"bw_simplex_per_side": 200, "bw_duplex_per_sheet": 300, "color_simplex_per_side": 1000, "color_duplex_per_sheet": 1800}},
                "minimum_order_paise": 0, "service_fee_paise": 0, "tax_rate_bps": 0,
                "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0,
            }, self.owner_id, tuple(DEFAULT_SETTINGS))
            cfg = shop_settings(conn, self.shop_id)
            cfg["printing"].update(automatic_enabled=True, manual_approval=True, approve_color=False, approve_large_jobs=False)
            save_setting(conn, self.shop_id, "printing", cfg["printing"], self.owner_id, tuple(DEFAULT_SETTINGS))
            code, _ = create_pairing_code(conn, self.shop_id, self.owner_id)
            paired = pair_agent(conn, code, "USB Host")
            self.agent_token = paired["token"]
            agent = authenticate_agent(conn, self.agent_token)
            update_heartbeat(conn, agent, "1.1.0", [
                {"name": "Canon L3110 Series", "status": "ready", "is_default": True, "color": False, "duplex": False, "paper_sizes": ["A4"], "driver_name": "Canon G3010 Mono"},
                {"name": "HP 540 Color", "status": "ready", "is_default": False, "color": True, "duplex": True, "paper_sizes": ["A4", "LETTER"], "driver_name": "HP Smart Tank 540 PCL3"},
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
        cj = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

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

    def test_printers_api_auto_configure_crud_rbac_and_job_override(self):
        # Owner logs in and provisions restricted staff login via /api/admin/staff
        owner_client = self._client()
        st, login_o = self._call(owner_client, "POST", "/api/auth/login", {"email": "owner@quick.test", "password": "quick print long passphrase 123"})
        self.assertEqual(st, 200)
        csrf = login_o["csrf_token"]

        st, _ = self._call(owner_client, "POST", "/api/admin/staff", {
            "name": "Counter Clerk", "email": "clerk@quick.test", "password": "clerk long passphrase 123",
            "permissions": {"orders.view": True, "printing.approve": True},
        }, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 201)

        # Staff without settings.manage can list printers (403 on mutations)
        staff_client = self._client()
        st, login = self._call(staff_client, "POST", "/api/auth/login", {"email": "clerk@quick.test", "password": "clerk long passphrase 123"})
        self.assertEqual(st, 200)
        staff_csrf = login["csrf_token"]
        st, data = self._call(staff_client, "GET", "/api/admin/printers")
        self.assertEqual(st, 200)
        self.assertEqual(len(data["discovered"]), 2)
        self.assertEqual(len(data["unconfigured"]), 2)
        st, _ = self._call(staff_client, "POST", "/api/admin/printers", {"name": "Blocked Printer", "role": "bw"}, {"X-CSRF-Token": staff_csrf})
        self.assertEqual(st, 403)

        # CSRF is enforced, auto-configure creates Canon L3110 (bw) and HP 540 Color (color)

        st, _ = self._call(owner_client, "POST", "/api/admin/printers/auto-configure", {})
        self.assertEqual(st, 403)

        st, auto_res = self._call(owner_client, "POST", "/api/admin/printers/auto-configure", {}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertEqual(auto_res["added"], 2)
        roles_by_name = {p["name"]: p["role"] for p in auto_res["printers"]}
        self.assertEqual(roles_by_name["Canon L3110 Series"], "bw")
        self.assertEqual(roles_by_name["HP 540 Color"], "color")
        preview_map = {item["key"]: item["printer"] for item in auto_res["routing_preview"]}
        self.assertEqual(preview_map["bw_a4"], "Canon L3110 Series")
        self.assertEqual(preview_map["color_a4"], "HP 540 Color")

        # Dashboard setup checklist reports printers=True now
        st, dash = self._call(owner_client, "GET", "/api/admin/dashboard")
        self.assertEqual(st, 200)
        self.assertTrue(dash["dashboard"]["setup"]["printers"])

        # Add manual backup printer, edit display_name, then delete it
        st, added = self._call(owner_client, "POST", "/api/admin/printers", {
            "name": "Epson_Backup", "display_name": "Backup Color", "role": "both", "color": True,
        }, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 201)
        backup_id = added["printer"]["id"]

        st, edited = self._call(owner_client, "PATCH", f"/api/admin/printers/{backup_id}", {
            "display_name": "Floor 2 Backup", "enabled": False,
        }, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertEqual(edited["printer"]["display_name"], "Floor 2 Backup")
        self.assertFalse(edited["printer"]["enabled"])

        # Create paid order with 1 B&W doc, approve automatic job, then override printer via /print-jobs/{id}/printer
        with closing(db.connect()) as conn, db.atomic(conn):
            shop = dict(conn.execute("SELECT * FROM shops WHERE id = ?", (self.shop_id,)).fetchone())
            cfg = shop_settings(conn, self.shop_id)
            draft, token = create_draft(conn, self.shop_id, "http-override-draft")
            add_document(conn, self.shop_id, draft["id"], "mono.pdf", _sample_pdf(1), cfg)
            order, _, _ = create_order(conn, shop, find_draft(conn, self.shop_id, token), token, "Meera", "9876543210", "counter", "http-ord-1", cfg)
            mark_counter_paid(conn, self.shop_id, order["id"], self.owner_id)

        st, detail = self._call(owner_client, "GET", f"/api/admin/orders/{order['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(detail["order"]["documents"][0]["recommended_printer"], "Canon L3110 Series")

        st, created = self._call(owner_client, "POST", f"/api/admin/orders/{order['id']}/print-jobs", {"method": "automatic"}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 201)
        job_id = created["jobs"][0]["id"]

        st, swapped = self._call(owner_client, "POST", f"/api/admin/print-jobs/{job_id}/printer", {"printer": "HP 540 Color"}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertEqual(swapped["job"]["target_printer"], "HP 540 Color")

        st, queue_data = self._call(staff_client, "GET", "/api/admin/print-jobs")
        self.assertEqual(st, 200)
        self.assertEqual(queue_data["jobs"][0]["effective_printer"], "HP 540 Color")

        st, deleted = self._call(owner_client, "DELETE", f"/api/admin/printers/{backup_id}", headers={"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertTrue(deleted["deleted"])

        st, denied_detect = self._call(staff_client, "POST", "/api/admin/printers/detect", {}, {"X-CSRF-Token": staff_csrf})
        self.assertEqual(denied_detect.get("error", {}).get("code"), "permission_denied")

        st, detected = self._call(owner_client, "POST", "/api/admin/printers/detect", {}, {"X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertIn("detection", detected)
        self.assertGreaterEqual(detected["detection"]["detected_count"], 2)
        self.assertIn("Detected", detected["detection"]["message"])

        # Next agent heartbeat receives scan_requested=True and clears it cleanly.
        req = urllib.request.Request(
            f"{self.base}/api/agent/heartbeat",
            data=json.dumps({"version": "1.1.0", "printers": []}).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {self.agent_token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as hb_resp:
            hb_data = json.loads(hb_resp.read())
        self.assertTrue(hb_data.get("scan_requested"))

    def test_migration_010_translates_cleanly_for_postgres(self):
        migs = Path(__file__).resolve().parent.parent / "migrations"
        for fname in ("011_printer_profiles.sql", "012_unattended_automation.sql"):
            statements = [stmt.strip() for stmt in (migs / fname).read_text(encoding="utf-8").split(";") if stmt.strip()]
            translated = "\n".join(filter(None, (postgres.translate_schema(stmt) for stmt in statements)))
            self.assertTrue(translated.strip())
        # Ensure both SQLite and PostgreSQL test environments actually apply migrations 011 and 012 cleanly.
        if config.DATABASE_URL:
            with closing(db.connect()) as c:
                job_cols = {
                    row[0]
                    for row in c.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = 'print_jobs'"
                    ).fetchall()
                }
                agent_cols = {
                    row[0]
                    for row in c.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = 'print_agents'"
                    ).fetchall()
                }
        else:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "m012.sqlite3"
                db.migrate(p)
                c = sqlite3.connect(p)
                job_cols = {row[1] for row in c.execute("PRAGMA table_info(print_jobs)").fetchall()}
                agent_cols = {row[1] for row in c.execute("PRAGMA table_info(print_agents)").fetchall()}
                c.close()
        self.assertIn("target_printer", job_cols)
        self.assertIn("pinned_printer", job_cols)
        self.assertIn("retry_after", job_cols)
        self.assertIn("routing_reason", job_cols)
        self.assertIn("scan_requested_at", agent_cols)


if __name__ == "__main__":
    unittest.main()
