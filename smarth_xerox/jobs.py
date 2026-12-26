"""Background job queue with Redis primary transport, DB persistent fallback, retries, and graceful drain."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from . import config
from .cache import CACHE
from .db import atomic, connect, is_postgres, now_iso
from .observability import METRICS, emit_alert, trace_span
from .resilience import retry_delay

LOGGER = logging.getLogger("smarth_xerox.jobs")
_REDIS_QUEUE_KEY = "bq:jobs:ready"
_REDIS_DEAD_KEY = "bq:jobs:dead"


def _handle_prepare_order_pdfs(payload: dict) -> None:
    shop_id = payload.get("shop_id", "")
    order_id = payload.get("order_id", "")
    if not shop_id or not order_id:
        return
    from .documents import DatabaseFile, document_path
    from .layout import render_document
    from .security import digest

    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id, storage_name, settings_json, page_count FROM documents "
            "WHERE shop_id = ? AND order_id = ? AND needs_review = 0 AND page_count IS NOT NULL",
            (shop_id, order_id),
        ).fetchall()
    finally:
        conn.close()
    for doc in rows:
        if doc["storage_name"].startswith("expired-"):
            continue
        settings = json.loads(doc["settings_json"])
        if "pages_per_sheet" not in settings:
            continue
        try:
            path = document_path(shop_id, doc["storage_name"])
            if config.DATABASE_URL:
                ready = DatabaseFile(shop_id, digest(f"{path.name}:{doc['settings_json']}")[:32] + ".pdf")
                if ready.is_file():
                    continue
                content, _ = render_document(path, settings, doc["page_count"])
                if len(content) > config.TRANSFER_CHUNK_BYTES:
                    ready.write_bytes(content)
            else:
                cache_key = f"prepared:{shop_id}:{doc['id']}:{digest(doc['settings_json'])[:16]}"
                if CACHE.get_bytes(cache_key) is None:
                    content, _ = render_document(path, settings, doc["page_count"])
                    CACHE.set_bytes(cache_key, content, ttl_seconds=900)
        except Exception as exc:
            LOGGER.warning("Background PDF pre-render skipped (%s)", type(exc).__name__)


def _handle_retention_cleanup(_payload: dict) -> None:
    from .retention import cleanup_expired
    cleanup_expired()


HANDLERS = {
    "prepare_order_pdfs": _handle_prepare_order_pdfs,
    "retention_cleanup": _handle_retention_cleanup,
}


def enqueue(job_type: str, payload: dict, *, shop_id: str | None = None,
            idempotency_key: str | None = None, delay_seconds: float = 0.0,
            max_attempts: int = 3) -> str | None:
    """Enqueue a background job to Redis (if configured) or persistent DB queue."""
    if job_type not in HANDLERS:
        raise ValueError(f"Unsupported background job type: {job_type}")
    job_id = str(uuid.uuid4())
    run_after = (datetime.now(timezone.utc) + timedelta(seconds=max(0.0, delay_seconds))).isoformat(timespec="seconds")
    envelope = {
        "id": job_id,
        "job_type": job_type,
        "shop_id": shop_id,
        "payload": payload,
        "attempts": 0,
        "max_attempts": max(1, max_attempts),
        "idempotency_key": idempotency_key,
    }
    client = CACHE.client()
    if client is not None and delay_seconds <= 0:
        try:
            if idempotency_key:
                # Deduplicate queued Redis jobs across instances with a short lock.
                if not client.set(f"bq:job_idem:{idempotency_key}", job_id, nx=True, ex=3600):
                    return None
            client.rpush(_REDIS_QUEUE_KEY, json.dumps(envelope, separators=(",", ":")))
            METRICS.inc("jobs_enqueued")
            return job_id
        except Exception:
            pass
    conn = connect()
    try:
        with atomic(conn):
            row = conn.execute(
                "INSERT OR IGNORE INTO background_jobs(id, job_type, shop_id, payload_json, status, attempts, "
                "max_attempts, run_after, idempotency_key, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?)",
                (job_id, job_type, shop_id, json.dumps(payload, separators=(",", ":")),
                 max(1, max_attempts), run_after, idempotency_key, now_iso(), now_iso()),
            )
            if idempotency_key and getattr(row, "rowcount", 1) == 0:
                return None
        METRICS.inc("jobs_enqueued")
        return job_id
    finally:
        conn.close()


def _execute_envelope(envelope: dict) -> None:
    handler = HANDLERS.get(envelope["job_type"])
    if handler is None:
        return
    with trace_span(f"job.{envelope['job_type']}", attributes={"shop_id": envelope.get("shop_id") or ""}):
        handler(envelope.get("payload") or {})


def process_next_db_job(worker_id: str) -> bool:
    """Claim and run one due job from the persistent DB queue. Returns True if a job ran."""
    conn = connect()
    job = None
    try:
        now = now_iso()
        with atomic(conn):
            if is_postgres(conn):
                row = conn.execute(
                    "SELECT id, job_type, shop_id, payload_json, attempts, max_attempts "
                    "FROM background_jobs WHERE status = 'queued' AND run_after <= ? "
                    "ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED",
                    (now,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id, job_type, shop_id, payload_json, attempts, max_attempts "
                    "FROM background_jobs WHERE status = 'queued' AND run_after <= ? "
                    "ORDER BY created_at ASC LIMIT 1",
                    (now,),
                ).fetchone()
            if row is not None:
                updated = conn.execute(
                    "UPDATE background_jobs SET status = 'running', locked_at = ?, worker_id = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'queued'",
                    (now, worker_id, now, row["id"]),
                ).rowcount
                if updated == 1:
                    job = dict(row)
    finally:
        conn.close()

    if job is None:
        return False

    try:
        _execute_envelope({
            "id": job["id"],
            "job_type": job["job_type"],
            "shop_id": job["shop_id"],
            "payload": json.loads(job["payload_json"]),
        })
        conn = connect()
        try:
            with atomic(conn):
                conn.execute(
                    "UPDATE background_jobs SET status = 'completed', updated_at = ? WHERE id = ?",
                    (now_iso(), job["id"]),
                )
        finally:
            conn.close()
        METRICS.inc("jobs_completed")
    except Exception as exc:
        attempts = int(job["attempts"]) + 1
        max_attempts = int(job["max_attempts"])
        dead = attempts >= max_attempts
        next_run = (datetime.now(timezone.utc) + timedelta(seconds=retry_delay(attempts))).isoformat(timespec="seconds")
        conn = connect()
        try:
            with atomic(conn):
                conn.execute(
                    "UPDATE background_jobs SET status = ?, attempts = ?, run_after = ?, last_error = ?, updated_at = ? WHERE id = ?",
                    ("dead" if dead else "queued", attempts, next_run, type(exc).__name__, now_iso(), job["id"]),
                )
        finally:
            conn.close()
        METRICS.inc("jobs_failed")
        if dead:
            emit_alert("background_job_dead", "error", {"job_type": job["job_type"], "job_id": job["id"]})
    return True


def process_next_redis_job(timeout_seconds: int = 1) -> bool:
    client = CACHE.client()
    if client is None:
        return False
    try:
        popped = client.blpop(_REDIS_QUEUE_KEY, timeout=max(1, timeout_seconds))
    except Exception:
        return False
    if not popped:
        return False
    _, raw = popped
    envelope = json.loads(raw.decode("utf-8"))
    try:
        _execute_envelope(envelope)
        METRICS.inc("jobs_completed")
    except Exception as exc:
        attempts = int(envelope.get("attempts", 0)) + 1
        max_attempts = int(envelope.get("max_attempts", 3))
        envelope["attempts"] = attempts
        envelope["last_error"] = type(exc).__name__
        METRICS.inc("jobs_failed")
        if attempts >= max_attempts:
            try:
                client.rpush(_REDIS_DEAD_KEY, json.dumps(envelope, separators=(",", ":")))
            except Exception:
                pass
            emit_alert("background_job_dead", "error", {"job_type": envelope.get("job_type"), "job_id": envelope.get("id")})
        else:
            delay = min(15.0, retry_delay(attempts, base_delay=0.5, max_delay=15.0))
            enqueue(
                envelope["job_type"],
                envelope.get("payload") or {},
                shop_id=envelope.get("shop_id"),
                delay_seconds=delay,
                max_attempts=max_attempts,
            )
    return True


def queue_depth() -> int:
    total = 0
    client = CACHE.client()
    if client is not None:
        try:
            total += int(client.llen(_REDIS_QUEUE_KEY))
        except Exception:
            pass
    try:
        conn = connect()
        try:
            row = conn.execute("SELECT count(*) FROM background_jobs WHERE status IN ('queued', 'running')").fetchone()
            total += int(row[0]) if row else 0
        finally:
            conn.close()
    except Exception:
        pass
    return total


def acquire_leader_lock(name: str, ttl_seconds: int = 300) -> bool:
    """Ensure scheduled tasks (like retention cleanup) run on only one instance per interval."""
    client = CACHE.client()
    if client is not None:
        try:
            return bool(client.set(f"bq:leader:{name}", str(uuid.uuid4()), nx=True, ex=ttl_seconds))
        except Exception:
            pass
    return True


def worker_loop(stop_event: threading.Event, *, worker_id: str | None = None, poll_interval: float = 1.0) -> None:
    wid = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    LOGGER.info("Background job worker started (%s)", wid)
    while not stop_event.is_set():
        did_work = False
        try:
            if CACHE.client() is not None:
                did_work = process_next_redis_job(timeout_seconds=1)
            if not did_work:
                did_work = process_next_db_job(wid)
        except Exception as exc:
            LOGGER.warning("Background worker iteration failed (%s)", type(exc).__name__)
        if not did_work:
            stop_event.wait(poll_interval)
    LOGGER.info("Background job worker stopped (%s)", wid)
