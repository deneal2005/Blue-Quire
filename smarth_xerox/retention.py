from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import config
from .accounts import log_action, notify, shop_settings
from .db import atomic, connect, now_iso
from .documents import document_path, _shop_directory

LOGGER = logging.getLogger("smarth_xerox.retention")


def cleanup_expired(conn=None) -> dict[str, int]:
    """Remove expired draft files and old files from finished orders, keeping business records."""
    own_connection = conn is None
    conn = conn or connect()
    removed_drafts = removed_order_files = 0
    try:
        shops = conn.execute("SELECT id FROM shops ORDER BY id").fetchall()
        for shop_row in shops:
            shop_id = shop_row["id"]
            settings = shop_settings(conn, shop_id)
            retention_days = max(1, min(90, int(settings["general"].get("retention_days", 7))))
            cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat(timespec="seconds")
            with atomic(conn):
                abandoned_cutoff = (datetime.now(timezone.utc) - timedelta(
                    days=getattr(config, "ABANDONED_ORDER_DAYS", 30))).isoformat(timespec="seconds")
                abandoned = conn.execute(
                    "SELECT o.id, o.ticket FROM orders o WHERE o.shop_id = ? AND o.payment_status = 'pending' "
                    "AND o.status IN ('awaiting_payment','payment_verification') AND o.updated_at < ? "
                    "AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.shop_id = o.shop_id AND p.order_id = o.id "
                    "AND (p.provider != 'counter' OR p.status != 'pending' OR p.claimed_at IS NOT NULL)) "
                    "AND NOT EXISTS (SELECT 1 FROM print_jobs j WHERE j.shop_id = o.shop_id AND j.order_id = o.id)",
                    (shop_id, abandoned_cutoff),
                ).fetchall()
                for order in abandoned:
                    conn.execute("UPDATE orders SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND id = ?",
                                 (now_iso(), shop_id, order["id"]))
                    log_action(conn, shop_id, None, "order.abandoned_expired", "order", order["id"],
                               {"retention_days": getattr(config, "ABANDONED_ORDER_DAYS", 30)})
                if abandoned:
                    notify(conn, shop_id, "owner", "Abandoned orders expired",
                           f"{len(abandoned)} stale unpaid ticket(s) were cancelled without changing financial records.")
                drafts = conn.execute(
                    "SELECT id FROM drafts WHERE shop_id = ? AND expires_at <= ?", (shop_id, now_iso())
                ).fetchall()
                for draft in drafts:
                    documents = conn.execute(
                        "SELECT storage_name FROM documents WHERE shop_id = ? AND draft_id = ?",
                        (shop_id, draft["id"]),
                    ).fetchall()
                    for document in documents:
                        try:
                            document_path(shop_id, document["storage_name"]).unlink(missing_ok=True)
                        except (FileNotFoundError, ValueError):
                            pass
                    conn.execute("DELETE FROM drafts WHERE shop_id = ? AND id = ?", (shop_id, draft["id"]))
                    removed_drafts += 1

                expired = conn.execute(
                    "SELECT d.id, d.storage_name FROM documents d JOIN orders o ON o.id = d.order_id AND o.shop_id = d.shop_id "
                    "WHERE d.shop_id = ? AND d.created_at < ? AND o.status IN ('completed','cancelled','failed') "
                    "AND d.storage_name NOT LIKE 'expired-%' "
                    "AND NOT EXISTS (SELECT 1 FROM print_jobs j WHERE j.shop_id = d.shop_id AND j.order_id = d.order_id "
                    "AND j.status IN ('queued','paused','claimed','downloading','submitting','submitted','spooler_reported','printing'))",
                    (shop_id, cutoff),
                ).fetchall()
                for document in expired:
                    try:
                        document_path(shop_id, document["storage_name"]).unlink(missing_ok=True)
                    except (FileNotFoundError, ValueError):
                        pass
                    conn.execute("UPDATE documents SET storage_name = ? WHERE shop_id = ? AND id = ?",
                                 (f"expired-{document['id']}", shop_id, document["id"]))
                    removed_order_files += 1
                # Reclaim files left by a process crash between disk write and DB
                # commit. Never follow symlinks or delete unknown file formats.
                import re
                orphan_cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).timestamp()
                orphans = 0
                directory = _shop_directory(shop_id)
                if config.DATABASE_URL:
                    orphans = conn.execute(
                        "DELETE FROM document_files WHERE shop_id = ? AND created_at < to_timestamp(?) AND NOT EXISTS "
                        "(SELECT 1 FROM documents d WHERE d.shop_id = document_files.shop_id AND d.storage_name = document_files.name)",
                        (shop_id, orphan_cutoff)).rowcount
                elif directory.is_dir():
                    for candidate in directory.iterdir():
                        if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_mtime >= orphan_cutoff:
                            continue
                        if not re.fullmatch(r"(?:[a-f0-9]{32}\.(?:pdf|jpg|jpeg|png)|\.[a-f0-9]{32}\.(?:pdf|jpg|jpeg|png)\.tmp)", candidate.name):
                            continue
                        if not conn.execute("SELECT 1 FROM documents WHERE shop_id = ? AND storage_name = ?",
                                            (shop_id, candidate.name)).fetchone():
                            candidate.unlink(missing_ok=True)
                            orphans += 1
                if abandoned or drafts or expired or orphans:
                    from .cache import invalidate_shop
                    invalidate_shop(shop_id)
                if drafts or expired or orphans:
                    log_action(conn, shop_id, None, "documents.retention_cleanup", "documents", None,
                               {"expired_drafts": len(drafts), "expired_order_files": len(expired),
                                "retention_days": retention_days, "orphan_files": orphans})
        if config.DATABASE_URL:
            conn.execute("DELETE FROM rate_limits WHERE ends_at < now()")
        return {"expired_drafts": removed_drafts, "expired_order_files": removed_order_files}
    finally:
        if own_connection:
            conn.close()
