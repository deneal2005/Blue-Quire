from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from .accounts import log_action, notify
from .db import atomic_operation, now_iso
from .pricing import selected_page_count
from .security import digest, random_token


ACTIVE_JOB_STATES = "('queued','paused','claimed','downloading','submitting','submitted','spooler_reported','printing')"


def _active_shop(conn, shop_id):
    if not conn.execute("SELECT 1 FROM shops WHERE id = ? AND status = 'active'", (shop_id,)).fetchone():
        raise ValueError("This shop is inactive.")


def _live_agent(conn, agent):
    current = conn.execute(
        "SELECT a.* FROM print_agents a JOIN shops s ON s.id = a.shop_id "
        "WHERE a.id = ? AND a.shop_id = ? AND a.revoked_at IS NULL AND s.status = 'active'",
        (agent["id"], agent["shop_id"]),
    ).fetchone()
    if not current:
        raise ValueError("This print agent has been revoked or its shop is inactive.")
    return dict(current)


def _order_can_start(conn, shop_id, order_id):
    return conn.execute(
        "SELECT 1 FROM orders o JOIN shops s ON s.id = o.shop_id WHERE o.id = ? AND o.shop_id = ? "
        "AND o.payment_status = 'paid' AND o.status != 'cancelled' AND s.status = 'active' "
        "AND NOT EXISTS (SELECT 1 FROM payments p JOIN refunds r ON r.payment_id = p.id AND r.shop_id = p.shop_id "
        "WHERE p.order_id = o.id AND p.shop_id = o.shop_id AND p.status IN ('paid','captured') "
        "AND r.status NOT IN ('failed','rejected') GROUP BY p.id HAVING sum(r.amount_paise) >= p.amount_paise)",
        (order_id, shop_id),
    ).fetchone() is not None


def _require_printable_order(conn, shop_id, order_id):
    if not _order_can_start(conn, shop_id, order_id):
        raise ValueError("This order is not available for printing. Verify payment, order status and pending refunds.")


def _set_order_state(conn, shop_id, order_id, status):
    conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE shop_id = ? AND id = ? "
                 "AND status != 'cancelled' AND payment_status = 'paid'",
                 (status, now_iso(), shop_id, order_id))


@atomic_operation
def create_pairing_code(conn: sqlite3.Connection, shop_id: str, actor_id: str) -> tuple[str, str]:
    _active_shop(conn, shop_id)
    code = random_token(24)
    created, expiry = now_iso(), (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds")
    conn.execute("INSERT INTO pairing_codes(code_hash, shop_id, expires_at, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
                 (digest(code), shop_id, expiry, actor_id, created))
    log_action(conn, shop_id, actor_id, "print_agent.pairing_code_created", "print_agent")
    return code, expiry


@atomic_operation
def pair_agent(conn: sqlite3.Connection, code: str, name: str) -> dict:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError("Enter a device name of 1 to 100 characters.")
    row = conn.execute("SELECT * FROM pairing_codes WHERE code_hash = ? AND consumed_at IS NULL AND expires_at > ?",
                       (digest(code), now_iso())).fetchone()
    if not row:
        raise ValueError("This pairing code is expired or has already been used.")
    _active_shop(conn, row["shop_id"])
    token, agent_id = random_token(48), str(uuid.uuid4())
    conn.execute("UPDATE pairing_codes SET consumed_at = ? WHERE code_hash = ? AND consumed_at IS NULL",
                 (now_iso(), digest(code)))
    if conn.execute("SELECT changes()").fetchone()[0] != 1:
        raise ValueError("This pairing code has already been used.")
    conn.execute(
        "INSERT INTO print_agents(id, shop_id, name, token_hash, created_at) VALUES (?, ?, ?, ?, ?)",
        (agent_id, row["shop_id"], name.strip(), digest(token), now_iso()),
    )
    log_action(conn, row["shop_id"], row["created_by"], "print_agent.paired", "print_agent", agent_id)
    return {"agent_id": agent_id, "shop_id": row["shop_id"], "name": name.strip(), "token": token}


def authenticate_agent(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token:
        return None
    row = conn.execute("SELECT id, shop_id, name, status, revoked_at, printers_json, version, "
                       "last_heartbeat_at, active_job_id FROM print_agents WHERE token_hash = ?",
                       (digest(token),)).fetchone()
    return dict(row) if row and not row["revoked_at"] and conn.execute(
        "SELECT 1 FROM shops WHERE id = ? AND status = 'active'", (row["shop_id"],)).fetchone() else None


@atomic_operation
def update_heartbeat(conn: sqlite3.Connection, agent: dict, version: str,
                     printers: list, active_job_id: str | None = None, last_error: str | None = None) -> None:
    _live_agent(conn, agent)
    if not isinstance(printers, list) or len(printers) > 50:
        raise ValueError("Printer inventory must be a list of at most 50 printers.")
    cleaned = []
    for printer in printers:
        if not isinstance(printer, dict) or not isinstance(printer.get("name"), str):
            raise ValueError("Printer inventory is invalid.")
        cleaned.append({
            "name": printer["name"][:160], "status": str(printer.get("status", "unknown"))[:60],
            "is_default": bool(printer.get("is_default", False)),
            "color": printer.get("color") if isinstance(printer.get("color"), bool) else None,
            "duplex": printer.get("duplex") if isinstance(printer.get("duplex"), bool) else None,
            "paper_sizes": [str(size)[:20] for size in printer.get("paper_sizes", [])[:30]]
            if isinstance(printer.get("paper_sizes", []), list) else [],
        })
    active = conn.execute(
        "SELECT id FROM print_jobs WHERE shop_id = ? AND agent_id = ? "
        "AND status IN ('claimed','downloading','submitting') LIMIT 1",
        (agent["shop_id"], agent["id"]),
    ).fetchone()
    active_job_id = active["id"] if active else None
    conn.execute(
        "UPDATE print_agents SET status = 'online', version = ?, printers_json = ?, active_job_id = ?, "
        "last_error = ?, last_heartbeat_at = ? WHERE id = ? AND shop_id = ? AND revoked_at IS NULL",
        (version[:40], json.dumps(cleaned, separators=(",", ":")), active_job_id,
         last_error[:500] if last_error else None, now_iso(), agent["id"], agent["shop_id"]),
    )


def list_agents(conn: sqlite3.Connection, shop_id: str) -> list[dict]:
    result = []
    for row in conn.execute("SELECT * FROM print_agents WHERE shop_id = ? ORDER BY created_at DESC", (shop_id,)):
        result.append({**dict(row), "printers": json.loads(row["printers_json"] or "[]"),
                       "token_hash": None})
        result[-1].pop("token_hash", None)
    return result


@atomic_operation
def create_print_jobs(conn: sqlite3.Connection, shop_id: str, order_id: str, method: str,
                      actor_id: str, shop_config: dict, risk_confirmed: bool = False,
                      reprint_confirmed: bool = False, retry_confirmed: bool = False) -> list[dict]:
    if method not in ("manual", "automatic"):
        raise ValueError("Choose manual or automatic printing.")
    order = conn.execute("SELECT * FROM orders WHERE shop_id = ? AND id = ?", (shop_id, order_id)).fetchone()
    if not order:
        raise ValueError("Order not found.")
    if order["payment_status"] != "paid":
        raise ValueError("Verify payment before creating a print job.")
    if order["status"] == "cancelled":
        raise ValueError("A cancelled order cannot be printed. Record a refund if payment was collected.")
    _require_printable_order(conn, shop_id, order_id)
    if method == "automatic" and not shop_config["printing"].get("automatic_enabled", False):
        raise ValueError("Automatic printing is disabled in shop settings.")
    documents = conn.execute("SELECT * FROM documents WHERE shop_id = ? AND order_id = ? ORDER BY created_at, id",
                             (shop_id, order_id)).fetchall()
    if not documents:
        raise ValueError("This order has no available documents.")
    from .layout import artifact_page_count, side_count
    jobs = []
    needs_risk_confirmation = False
    if any(document["storage_name"].startswith("expired-") for document in documents):
        raise ValueError("This order's private documents expired under the shop retention policy and cannot be reprinted.")
    if method == "automatic":
        for document in documents:
            document_settings = json.loads(document["settings_json"])
            if (document_settings.get("color") == "color" and shop_config["printing"].get("approve_color", True)):
                needs_risk_confirmation = True
            if artifact_page_count(side_count(selected_page_count(document_settings.get("page_selection", "all"), document["page_count"]) or 0, document_settings), document_settings) * document_settings.get("copies", 1) >= shop_config["printing"].get("large_job_pages", 100) \
                    and shop_config["printing"].get("approve_large_jobs", True):
                needs_risk_confirmation = True
        if needs_risk_confirmation and not risk_confirmed:
            raise ValueError("Confirm the color or high-page-count print warning before approving this automatic job.")
    created_jobs = 0
    for document in documents:
        active_jobs = conn.execute(
            "SELECT * FROM print_jobs WHERE shop_id = ? AND order_id = ? AND document_id = ? "
            f"AND status IN {ACTIVE_JOB_STATES} ORDER BY created_at DESC LIMIT 2",
            (shop_id, order_id, document["id"]),
        ).fetchall()
        if len(active_jobs) > 1:
            raise ValueError("Multiple earlier print jobs exist for one document. Resolve them before approving new output.")
        existing = active_jobs[0] if active_jobs else None
        if existing:
            if existing["method"] != method:
                raise ValueError("This document already has an active print job using another method. Cancel or resolve it first.")
            jobs.append(dict(existing))
            continue
        previous = conn.execute(
            "SELECT * FROM print_jobs WHERE shop_id = ? AND order_id = ? AND document_id = ? ORDER BY created_at DESC, rowid DESC",
            (shop_id, order_id, document["id"]),
        ).fetchall()
        previous_attempts = len(previous)
        completed = next((j for j in previous if j["status"] == "completed"), None)
        if completed and not reprint_confirmed:
            # Don't print completed documents again while retrying another document.
            jobs.append(dict(completed))
            continue
        if previous and not (retry_confirmed or reprint_confirmed) and previous[0]["status"] != "cancelled":
            earlier = previous[0]
            safely_resolved = conn.execute(
                "SELECT 1 FROM print_job_attempts WHERE print_job_id = ? AND state = 'not_printed_confirmed'",
                (earlier["id"],),
            ).fetchone()
            if not safely_resolved:
                raise ValueError("This document has an earlier print attempt. Confirm that the earlier copy is accounted for before retrying.")
        if previous_attempts >= shop_config["printing"].get("retry_limit", 2) + 1:
            raise ValueError("This document has reached the configured print retry limit.")
        if document["page_count"] is None or document["needs_review"]:
            raise ValueError("Verify this document's page count before approving printing.")
        settings = json.loads(document["settings_json"])
        pages = selected_page_count(settings.get("page_selection", "all"), document["page_count"])
        copies = settings.get("copies", 1)
        if method == "automatic" and (artifact_page_count(side_count(pages, settings), settings) * copies > shop_config["printing"].get("max_pages_per_job", 200)
                                        or copies > shop_config["printing"].get("max_copies", 20)):
            raise ValueError("This job exceeds the shop's automatic print limit.")
        job_id = str(uuid.uuid4())
        dedupe = f"{order_id}:{document['id']}:{method}:{previous_attempts + 1}"
        conn.execute(
            "INSERT INTO print_jobs(id, shop_id, order_id, document_id, method, status, dedupe_key, attempts, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
            (job_id, shop_id, order_id, document["id"], method, dedupe, previous_attempts, now_iso(), now_iso()),
        )
        conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, state, detail, created_at) VALUES (?, ?, ?, 'queued', ?, ?)",
                     (str(uuid.uuid4()), shop_id, job_id, f"Approved by {actor_id}", now_iso()))
        jobs.append(dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()))
        created_jobs += 1
    if not created_jobs:
        return jobs
    if not conn.execute("SELECT 1 FROM print_jobs WHERE shop_id = ? AND order_id = ? AND status IN "
                        "('claimed','downloading','submitting','submitted','spooler_reported','printing')",
                        (shop_id, order_id)).fetchone():
        _set_order_state(conn, shop_id, order_id, "queued")
    log_action(conn, shop_id, actor_id, f"print.{method}.approved", "order", order_id, {"job_count": created_jobs, "retry_confirmed": retry_confirmed, "reprint_confirmed": reprint_confirmed})
    notify(conn, shop_id, "owner", f"{method.title()} printing queued", f"{order['ticket']} has {created_jobs} new document job(s) in the queue.", order_id)
    return jobs


@atomic_operation
def claim_next_job(conn: sqlite3.Connection, agent: dict, shop_config: dict) -> dict | None:
    agent = _live_agent(conn, agent)
    if not shop_config["printing"].get("automatic_enabled", False):
        return None
    stale_before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    stale = conn.execute(
        "SELECT * FROM print_jobs WHERE shop_id = ? AND status IN ('claimed', 'downloading') AND updated_at < ?",
        (agent["shop_id"], stale_before),
    ).fetchall()
    for job in stale:
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = 'Agent stopped responding during the job.', updated_at = ? WHERE id = ?",
                     (now_iso(), job["id"]))
        conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ? AND active_job_id = ?", (job["agent_id"], job["id"]))
        _set_order_state(conn, agent["shop_id"], job["order_id"], "failed")
        notify(conn, agent["shop_id"], "owner", "Print agent stopped responding",
               "A claimed document did not reach spooler submission. Staff can review and retry.", job["order_id"])
    active = conn.execute("SELECT id FROM print_jobs WHERE shop_id = ? AND agent_id = ? AND status IN ('claimed','downloading','submitting')",
                          (agent["shop_id"], agent["id"])).fetchone()
    if active:
        return None
    candidate = conn.execute(
        "SELECT j.*, o.ticket, o.payment_status, d.original_name, d.storage_name, d.mime_type, d.size_bytes, "
        "d.page_count, d.settings_json FROM print_jobs j JOIN orders o ON o.id = j.order_id AND o.shop_id = j.shop_id "
        "JOIN documents d ON d.id = j.document_id AND d.shop_id = j.shop_id "
        "WHERE j.shop_id = ? AND j.method = 'automatic' AND j.status = 'queued' AND o.payment_status = 'paid' AND o.status != 'cancelled' "
        "AND d.storage_name NOT LIKE 'expired-%' AND d.needs_review = 0 "
        f"AND NOT EXISTS (SELECT 1 FROM print_jobs j2 WHERE j2.shop_id = j.shop_id AND j2.document_id = j.document_id "
        f"AND j2.id != j.id AND j2.status IN {ACTIVE_JOB_STATES}) "
        "AND NOT EXISTS (SELECT 1 FROM payments p JOIN refunds r ON r.payment_id = p.id AND r.shop_id = p.shop_id "
        "WHERE p.order_id = o.id AND p.shop_id = o.shop_id AND p.status IN ('paid','captured') "
        "AND r.status NOT IN ('failed','rejected') GROUP BY p.id HAVING sum(r.amount_paise) >= p.amount_paise) "
        "ORDER BY j.priority DESC, j.created_at ASC LIMIT 1",
        (agent["shop_id"],),
    ).fetchone()
    if not candidate:
        return None
    printers = json.loads(agent.get("printers_json") or "[]")
    if not printers:
        return None
    settings = json.loads(candidate["settings_json"])
    configured = shop_config["printing"].get("color_printer" if settings.get("color") == "color" else "default_printer", "")
    printer = next((p for p in printers if p.get("name") == configured and p.get("status") == "ready"), None) if configured else None
    if printer is None and not configured:
        printer = next((p for p in printers if p.get("is_default") and p.get("status") == "ready"), None)
    if printer is None and not configured:
        printer = next((p for p in printers if p.get("status") == "ready"), None)
    if not printer:
        return None
    if settings.get("color") == "color" and printer.get("color") is False:
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = 'Selected printer does not support color.', updated_at = ? WHERE id = ?",
                     (now_iso(), candidate["id"]))
        return None
    if settings.get("sides") == "double" and printer.get("duplex") is False:
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = 'Selected printer does not support duplex printing.', updated_at = ? WHERE id = ?",
                     (now_iso(), candidate["id"]))
        return None
    requested_paper = settings.get("paper_size", "A4").upper()
    if printer.get("paper_sizes") and requested_paper not in printer["paper_sizes"]:
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = 'Selected printer does not report support for this paper size.', updated_at = ? WHERE id = ?",
                     (now_iso(), candidate["id"]))
        return None
    changed = conn.execute(
        "UPDATE print_jobs SET status = 'claimed', agent_id = ?, attempts = attempts + 1, updated_at = ? "
        "WHERE id = ? AND status = 'queued'",
        (agent["id"], now_iso(), candidate["id"]),
    ).rowcount
    if changed != 1:
        return None
    conn.execute("UPDATE print_agents SET active_job_id = ? WHERE id = ?", (candidate["id"], agent["id"]))
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, created_at) VALUES (?, ?, ?, ?, 'claimed', ?)",
                 (str(uuid.uuid4()), agent["shop_id"], candidate["id"], agent["id"], now_iso()))
    from .layout import artifact_page_count, landscape, side_count
    composed = "pages_per_sheet" in settings
    printed_sides = side_count(selected_page_count(settings.get("page_selection", "all"), candidate["page_count"]), settings) if composed else candidate["page_count"]
    output_pages = artifact_page_count(printed_sides, settings) if composed else printed_sides
    agent_settings = {**settings, "page_selection": "all", "pages_per_sheet": 1,
                      "orientation": "landscape" if landscape(settings) else "portrait"} if composed else settings
    return {"id": candidate["id"], "ticket": candidate["ticket"], "name": candidate["original_name"],
            "mime_type": "application/pdf" if composed else candidate["mime_type"], "page_count": output_pages,
            "settings": agent_settings, "printer": printer["name"], "download_path": f"/api/agent/jobs/{candidate['id']}/document"}


@atomic_operation
def agent_job_state(conn: sqlite3.Connection, agent: dict, job_id: str) -> dict | None:
    _live_agent(conn, agent)
    row = conn.execute("SELECT id, status FROM print_jobs WHERE id = ? AND shop_id = ? AND agent_id = ?",
                       (job_id, agent["shop_id"], agent["id"])).fetchone()
    return dict(row) if row else None


@atomic_operation
def agent_document(conn: sqlite3.Connection, agent: dict, job_id: str) -> dict | None:
    _live_agent(conn, agent)
    row = conn.execute(
        "SELECT d.shop_id, d.storage_name, d.original_name, d.mime_type, d.settings_json, d.page_count, j.order_id FROM print_jobs j "
        "JOIN documents d ON d.id = j.document_id AND d.shop_id = j.shop_id "
        "WHERE j.id = ? AND j.shop_id = ? AND j.agent_id = ? AND j.status IN ('claimed','downloading')",
        (job_id, agent["shop_id"], agent["id"]),
    ).fetchone()
    if not row or row["storage_name"].startswith("expired-") or not _order_can_start(conn, row["shop_id"], row["order_id"]):
        return None
    conn.execute("UPDATE print_jobs SET status = 'downloading', updated_at = ? WHERE id = ?", (now_iso(), job_id))
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, created_at) VALUES (?, ?, ?, ?, 'downloaded', ?)",
                 (str(uuid.uuid4()), agent["shop_id"], job_id, agent["id"], now_iso()))
    return dict(row)


@atomic_operation
def report_job(conn: sqlite3.Connection, agent: dict, job_id: str, state: str,
               detail: str = "", spooler_job_id: str | None = None) -> dict:
    _live_agent(conn, agent)
    if not isinstance(detail, str) or (spooler_job_id is not None and
                                      (not isinstance(spooler_job_id, str) or len(spooler_job_id) > 200)):
        raise ValueError("Invalid print job report details.")
    if state not in ("submission_started", "submitted", "failed", "spooler_reported"):
        raise ValueError("Unsupported print agent job state.")
    job = conn.execute("SELECT * FROM print_jobs WHERE id = ? AND shop_id = ? AND agent_id = ?",
                       (job_id, agent["shop_id"], agent["id"])).fetchone()
    if not job:
        raise ValueError("Print job not found for this agent.")
    if job["status"] in ("submitted", "spooler_reported", "completed") and state == "submitted":
        return dict(job)
    if job["status"] in ("spooler_reported", "completed") and state == "spooler_reported":
        return dict(job)
    if job["status"] == "failed" and state == "failed":
        return dict(job)
    if state == "submission_started" and job["status"] not in ("claimed", "downloading"):
        raise ValueError("This job is not ready to start spooler submission.")
    if state == "submitted" and job["status"] != "submitting":
        raise ValueError("This job has not recorded a spooler submission start.")
    if state == "spooler_reported" and job["status"] != "submitted":
        raise ValueError("This job has not been submitted to the printer spooler.")
    if state == "failed" and job["status"] not in ("claimed", "downloading"):
        raise ValueError("This job cannot accept that update.")
    timestamp = now_iso()
    if state == "submission_started":
        _require_printable_order(conn, agent["shop_id"], job["order_id"])
        if conn.execute(f"SELECT 1 FROM print_jobs WHERE shop_id = ? AND document_id = ? AND id != ? AND status IN {ACTIVE_JOB_STATES}",
                        (agent["shop_id"], job["document_id"], job_id)).fetchone():
            raise ValueError("Another active print job exists for this document. Resolve it before submission.")
        conn.execute("UPDATE print_jobs SET status = 'submitting', updated_at = ? WHERE id = ?", (timestamp, job_id))
        _set_order_state(conn, agent["shop_id"], job["order_id"], "printing")
    elif state == "failed":
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                     (detail[:500] or "The printer agent reported a failure.", timestamp, job_id))
        conn.execute("UPDATE print_agents SET active_job_id = NULL, last_error = ? WHERE id = ?",
                     (detail[:500] or "Print job failed", agent["id"]))
        _set_order_state(conn, agent["shop_id"], job["order_id"], "failed")
        notify(conn, agent["shop_id"], "owner", "Automatic print failed", detail[:400] or "The Print Agent could not submit the job.", job["order_id"])
    else:
        status = "submitted" if state == "submitted" else "spooler_reported"
        conn.execute("UPDATE print_jobs SET status = ?, spooler_job_id = coalesce(?, spooler_job_id), error_message = NULL, updated_at = ? WHERE id = ?",
                     (status, spooler_job_id, timestamp, job_id))
        if state == "submitted":
            conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ?", (agent["id"],))
            _set_order_state(conn, agent["shop_id"], job["order_id"], "printing")
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (str(uuid.uuid4()), agent["shop_id"], job_id, agent["id"], state, detail[:500] or None, timestamp))
    log_action(conn, agent["shop_id"], None, f"print_agent.{state}", "print_job", job_id)
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


@atomic_operation
def owner_confirm_printed(conn: sqlite3.Connection, shop_id: str, job_id: str, actor_id: str,
                          *, binding_confirmed: bool = False) -> dict:
    job = conn.execute("SELECT * FROM print_jobs WHERE shop_id = ? AND id = ?", (shop_id, job_id)).fetchone()
    if not job:
        raise ValueError("Print job not found.")
    if job["status"] == "completed":
        return dict(job)
    if job["status"] not in ("submitted", "spooler_reported", "submitting") and not (
            job["status"] in ("queued", "printing") and job["method"] == "manual"):
        raise ValueError("This print job cannot be marked physically printed from its current state.")
    if job["method"] == "manual" and job["status"] == "queued":
        _require_printable_order(conn, shop_id, job["order_id"])
    document = conn.execute("SELECT settings_json FROM documents WHERE shop_id = ? AND order_id = ? AND id = ?",
                            (shop_id, job["order_id"], job["document_id"])).fetchone()
    if not document:
        raise ValueError("Print job document not found.")
    binding_required = "binding" in json.loads(document["settings_json"]).get("add_ons", [])
    if binding_required and binding_confirmed is not True:
        raise ValueError("This document requires binding. Confirm every printed copy has also been bound before completing the job.")
    conn.execute("UPDATE print_jobs SET status = 'completed', updated_at = ? WHERE id = ?", (now_iso(), job_id))
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, state, detail, created_at) VALUES (?, ?, ?, 'physically_confirmed', ?, ?)",
                 (str(uuid.uuid4()), shop_id, job_id, f"Confirmed by {actor_id}" + ("; binding confirmed" if binding_required else ""), now_iso()))
    conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ? AND active_job_id = ?", (job["agent_id"], job_id))
    unfinished = conn.execute(
        "SELECT 1 FROM documents d WHERE d.shop_id = ? AND d.order_id = ? AND NOT EXISTS "
        "(SELECT 1 FROM print_jobs j WHERE j.shop_id = d.shop_id AND j.document_id = d.id "
        "AND j.order_id = d.order_id AND j.status = 'completed') LIMIT 1", (shop_id, job["order_id"])).fetchone()
    active = conn.execute(f"SELECT 1 FROM print_jobs WHERE shop_id = ? AND order_id = ? AND status IN {ACTIVE_JOB_STATES}",
                          (shop_id, job["order_id"])).fetchone()
    if not unfinished and not active:
        _set_order_state(conn, shop_id, job["order_id"], "completed")
        notify(conn, shop_id, "owner", "Print jobs completed", "All document print jobs were confirmed by shop staff.", job["order_id"])
    log_action(conn, shop_id, actor_id, "print.physically_confirmed", "print_job", job_id,
               {"binding_confirmed": binding_required})
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


@atomic_operation
def resolve_unknown_submission(conn: sqlite3.Connection, shop_id: str, job_id: str,
                               result: str, actor_id: str, *, binding_confirmed: bool = False) -> dict:
    job = conn.execute("SELECT * FROM print_jobs WHERE shop_id = ? AND id = ? AND method = 'automatic'",
                       (shop_id, job_id)).fetchone()
    if not job or job["status"] != "submitting":
        raise ValueError("This job does not have an unknown spooler result to review.")
    if result == "printed":
        return owner_confirm_printed(conn, shop_id, job_id, actor_id, binding_confirmed=binding_confirmed)
    if result != "not_printed":
        raise ValueError("Check the printer and choose whether it printed or did not print.")
    detail = "Spooler output was checked by staff; no print was found. Safe to retry."
    conn.execute("UPDATE print_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE shop_id = ? AND id = ?",
                 (detail, now_iso(), shop_id, job_id))
    conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ?", (job["agent_id"],))
    _set_order_state(conn, shop_id, job["order_id"], "failed")
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, state, detail, created_at) VALUES (?, ?, ?, 'not_printed_confirmed', ?, ?)",
                 (str(uuid.uuid4()), shop_id, job_id, f"Confirmed by {actor_id}", now_iso()))
    log_action(conn, shop_id, actor_id, "print.unknown_submission_resolved", "print_job", job_id,
               {"result": "not_printed"})
    notify(conn, shop_id, "owner", "Print job ready for retry", detail, job["order_id"])
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


@atomic_operation
def update_queue_job(conn: sqlite3.Connection, shop_id: str, job_id: str, action: str,
                     actor_id: str, priority: int | None = None) -> dict:
    job = conn.execute("SELECT * FROM print_jobs WHERE shop_id = ? AND id = ?", (shop_id, job_id)).fetchone()
    if not job:
        raise ValueError("Print job not found.")
    if action == "priority":
        if isinstance(priority, bool) or not isinstance(priority, int) or not -100 <= priority <= 100:
            raise ValueError("Queue priority must be a whole number between -100 and 100.")
        conn.execute("UPDATE print_jobs SET priority = ?, updated_at = ? WHERE shop_id = ? AND id = ?",
                     (priority, now_iso(), shop_id, job_id))
    elif action == "pause" and job["status"] == "queued":
        conn.execute("UPDATE print_jobs SET status = 'paused', updated_at = ? WHERE shop_id = ? AND id = ?",
                     (now_iso(), shop_id, job_id))
    elif action == "resume" and job["status"] == "paused":
        _require_printable_order(conn, shop_id, job["order_id"])
        conn.execute("UPDATE print_jobs SET status = 'queued', updated_at = ? WHERE shop_id = ? AND id = ?",
                     (now_iso(), shop_id, job_id))
    elif action == "cancel" and job["status"] in ("queued", "paused", "claimed", "downloading"):
        conn.execute("UPDATE print_jobs SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND id = ?",
                     (now_iso(), shop_id, job_id))
        conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ? AND active_job_id = ?",
                     (job["agent_id"], job_id))
    else:
        raise ValueError("This job cannot be paused or resumed from its current state.")
    log_action(conn, shop_id, actor_id, f"print.queue.{action}", "print_job", job_id,
               {"priority": priority} if action == "priority" else {})
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


@atomic_operation
def manual_job_state(conn: sqlite3.Connection, shop_id: str, job_id: str,
                     status: str, actor_id: str, detail: str = "", *, binding_confirmed: bool = False) -> dict:
    job = conn.execute("SELECT * FROM print_jobs WHERE shop_id = ? AND id = ? AND method = 'manual'",
                       (shop_id, job_id)).fetchone()
    if not job:
        raise ValueError("Manual print job not found.")
    if status == job["status"]:
        return dict(job)
    if status == "printing" and job["status"] == "queued":
        _require_printable_order(conn, shop_id, job["order_id"])
        if conn.execute(f"SELECT 1 FROM print_jobs WHERE shop_id = ? AND document_id = ? AND id != ? AND status IN {ACTIVE_JOB_STATES}",
                        (shop_id, job["document_id"], job_id)).fetchone():
            raise ValueError("Another active print job exists for this document. Resolve it before printing.")
        conn.execute("UPDATE print_jobs SET status = 'printing', updated_at = ? WHERE id = ?",
                     (now_iso(), job_id))
        _set_order_state(conn, shop_id, job["order_id"], "printing")
        conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, state, detail, created_at) "
                     "VALUES (?, ?, ?, 'manual_printing', ?, ?)",
                     (str(uuid.uuid4()), shop_id, job_id, f"Started by {actor_id}", now_iso()))
        log_action(conn, shop_id, actor_id, "print.manual_started", "print_job", job_id)
        return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())
    if status == "failed" and job["status"] in ("queued", "printing"):
        conn.execute("UPDATE print_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                     (detail[:500] or "Manual printing failed.", now_iso(), job_id))
        _set_order_state(conn, shop_id, job["order_id"], "failed")
        notify(conn, shop_id, "owner", "Manual print failed", detail[:400] or "Switch this job to automatic printing or retry manually.", job["order_id"])
        log_action(conn, shop_id, actor_id, "print.manual_failed", "print_job", job_id)
        return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())
    if status == "completed":
        return owner_confirm_printed(conn, shop_id, job_id, actor_id, binding_confirmed=binding_confirmed)
    raise ValueError("This manual print job cannot accept that state transition.")
