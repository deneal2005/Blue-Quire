from __future__ import annotations

import base64
import csv
import io
import json
import logging
import math
import re
import sqlite3
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from email import policy
from email.parser import BytesParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import config
from .accounts import (DEFAULT_SETTINGS, PERMISSION_NAMES, authenticate, log_action, membership, normalized_email,
                       notify, save_setting, shop_settings)
from .billing import (BillingNotFound, accepting_orders, count_pages, owner_overview,
                      record_payment, request_plan, shop_state, update_plan,
                      update_rules, void_payment)
from .cache import CACHE, invalidate_platform, invalidate_shop
from .db import atomic, connect, db_cache_stamp, migrate, now_iso, pool_stats
from .documents import add_document, document_path
from .jobs import enqueue, queue_depth
from .layout import LayoutBusy
from .observability import METRICS, SpanKind, emit_alert, extract_context, request_context, trace_span
from .orders import (cancel_by_customer, create_draft, create_order, draft_documents, find_draft,
                     finalize_page_count_review, quote_draft, update_document_settings, tracking_order)
from .payments import (PaymentGatewayError, create_razorpay_attempt, mark_counter_paid,
                       create_refund, process_webhook, reject_payment_claim, report_upi_payment,
                       upi_request, verify_callback, verify_upi_webhook)
from .printing import (add_shop_printer, agent_document, authenticate_agent, auto_configure_printers,
                       claim_next_job, collect_shop_live_printers, create_pairing_code,
                       create_print_jobs, delete_shop_printer, detect_shop_printers, list_agents,
                       list_shop_printers, manual_job_state, normalize_printer_profiles,
                       owner_confirm_printed, pair_agent, report_job, resolve_unknown_submission,
                       select_printer_for_job, set_job_printer, shop_queue_snapshot,
                       sync_legacy_printer_fields, update_heartbeat, update_queue_job,
                       update_shop_printer)
from .qrcode import svg as make_qr_svg
from .security import (RateLimiter, RedisRateLimiter, SESSION_TTL_HOURS, SharedRateLimiter, csrf_valid, digest,
                       has_permission, issue_session, list_user_sessions, password_hash, rotate_session,
                       safe_equal, session_user, verify_password)
from .signin import (approve_shop, check_sign_up, clear_two_step, create_reset_link, enable_two_step, finish_reset,
                     reset_user, sign_up, start_two_step, use_second_step)
from .upi import clean_upi_id

LOGGER = logging.getLogger("smarth_xerox")
SECURITY_LOGGER = logging.getLogger("smarth_xerox.security")
LOGIN_WINDOW_SECONDS = 900
LOGIN_IP_LIMIT = 30
LOGIN_ACCOUNT_LIMIT = 8
ORDER_STATUS_FILTERS = frozenset({
    "payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents",
    "ready_for_printing", "printing", "partially_completed", "ready_for_collection",
    "completed", "cancelled", "failed",
})
PAYMENT_STATUS_FILTERS = frozenset({"pending", "paid", "partially_refunded", "refunded", "failed"})


def _escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _encode_cursor(*parts: str) -> str:
    raw = json.dumps(list(parts), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str | None, expected_len: int = 2) -> list[str] | None:
    if not token:
        return None
    if not isinstance(token, str) or len(token) > 256 or not token.isascii():
        raise HttpError(400, "invalid_pagination", "Invalid pagination cursor.")
    try:
        padded = token + "=" * (-len(token) % 4)
        parsed = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise HttpError(400, "invalid_pagination", "Invalid pagination cursor.") from exc
    if not isinstance(parsed, list) or len(parsed) != expected_len or not all(isinstance(p, str) for p in parsed):
        raise HttpError(400, "invalid_pagination", "Invalid pagination cursor.")
    return parsed


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str | list[str]] = field(default_factory=dict)


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.headers = headers or {}


def json_response(status: int, payload: dict, headers: dict[str, str | list[str]] | None = None) -> Response:
    return Response(status, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
                    headers=headers or {})


def multipart_files(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    if not content_type.lower().startswith("multipart/form-data") or "\r" in content_type or "\n" in content_type:
        raise HttpError(400, "invalid_multipart", "Upload form data is invalid.")
    boundary = None
    try:
        content_type_header = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + b"\r\n"
        )["Content-Type"]
        if content_type_header:
            boundary = content_type_header.params.get("boundary")
    except Exception:
        boundary = None
    if not boundary or not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", boundary):
        raise HttpError(400, "invalid_multipart", "Upload form data is invalid.")
    mime = (f'Content-Type: multipart/form-data; boundary="{boundary}"\r\n'
            "MIME-Version: 1.0\r\n\r\n").encode() + body
    message = BytesParser(policy=policy.default).parsebytes(mime)
    if not message.is_multipart():
        raise HttpError(400, "invalid_multipart", "Upload form data is invalid.")
    files = []
    for part in message.iter_parts():
        disposition = part.get_content_disposition()
        field_name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if disposition == "form-data" and field_name == "files" and filename is not None:
            files.append((filename, part.get_payload(decode=True) or b""))
    if not files:
        raise HttpError(400, "missing_files", "Choose one or more documents to upload.")
    return files


class RecentPreviews:
    """The last few preview pictures, so paging back or reopening one is instant."""

    def __init__(self, max_bytes: int = 24 * 1024 ** 2):
        self.max_bytes, self.size, self.lock = max_bytes, 0, threading.Lock()
        self.items: OrderedDict[tuple, tuple[bytes, int]] = OrderedDict()

    def get(self, key):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
            return self.items.get(key)

    def keep(self, key, value):
        with self.lock:
            if key not in self.items:
                self.items[key] = value
                self.size += len(value[0])
            while self.size > self.max_bytes:
                self.size -= len(self.items.popitem(last=False)[1][0])
        return value


class Application:
    def __init__(self):
        migrate()
        self.rate_limiter = RedisRateLimiter(SharedRateLimiter(connect) if config.DATABASE_URL else RateLimiter())
        self.previews = RecentPreviews()
        # Password hashing is intentionally memory/CPU intensive. Cap parallel sign-ins.
        self.auth_slots = threading.BoundedSemaphore(4)
        self.is_draining = False

    def handle(self, method: str, target: str, headers, body: bytes, remote_ip: str) -> Response:
        conn = None
        req_id = headers.get("X-Request-Id", "")
        if not isinstance(req_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", req_id):
            req_id = uuid.uuid4().hex[:16]
        response: Response | None = None
        try:
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
                raise HttpError(400, "invalid_target", "The request target is invalid.")
            path = unquote(parsed.path, errors="strict")
            if len(path) > 2048 or any(ord(char) < 32 for char in path):
                raise HttpError(400, "invalid_target", "The request target is invalid.")
            with request_context(request_id=req_id, method=method, route=path), trace_span(
                "http.request", kind=SpanKind.SERVER, parent_context=extract_context(headers),
                attributes={"http.method": method, "url.path": path, "http.request_id": req_id},
            ):
                if (config.ENV.lower() == "production" and not path.startswith("/api/health")
                        and headers.get("X-Forwarded-Proto", "").strip().lower() == "http"):
                    raise HttpError(403, "insecure_transport", "HTTPS is required in production.")
                if path == "/api/health/live" and method == "GET":
                    response = json_response(200, {"status": "alive", "draining": self.is_draining})
                    response.headers.setdefault("X-Request-Id", req_id)
                    return response
                query = parse_qs(parsed.query, max_num_fields=64)
                if method in ("POST", "PUT", "PATCH", "DELETE"):
                    self._check_origin(headers)
                self._check_abuse(method, path, remote_ip)
                if path.startswith("/api/"):
                    conn = connect()
                    response = self._ranged(headers, self._api(conn, method, path, query, headers, body, remote_ip))
                else:
                    response = json_response(404, {"error": {"code": "not_found", "message": "This route was not found."}})
        except HttpError as error:
            if error.status in (401, 403):
                SECURITY_LOGGER.warning("Access rejected (%s)", error.code, extra={"event": error.code, "severity": "warning"})
            response = json_response(error.status, {"error": {"code": error.code, "message": error.message}}, error.headers)
        except LayoutBusy as error:
            response = json_response(503, {"error": {"code": "layout_busy", "message": str(error)}}, {"Retry-After": "3"})
        except (ValueError, KeyError) as error:
            response = json_response(422, {"error": {"code": "invalid_request", "message": str(error)}})
        except sqlite3.IntegrityError:
            response = json_response(409, {"error": {"code": "conflict", "message": "This change conflicts with an existing record."}})
        except sqlite3.OperationalError as error:
            LOGGER.warning("Database request failed (%s)", type(error).__name__)
            response = json_response(503, {"error": {"code": "service_busy", "message": "The service is temporarily busy. Please retry."}},
                                     {"Retry-After": "2"})
        except Exception as error:
            # Provider exception messages and URLs may contain secret or personal data.
            LOGGER.error("Request failed (%s / %s)", method, type(error).__name__)
            response = json_response(500, {"error": {"code": "internal_error", "message": "The request could not be completed."}})
        finally:
            if conn is not None:
                conn.close()
        response.headers.setdefault("X-Request-Id", req_id)
        return response

    @staticmethod
    def _check_origin(headers) -> None:
        origin = headers.get("Origin")
        fetch_site = headers.get("Sec-Fetch-Site", "").lower()
        # Non-browser clients (the print agent and signed payment webhooks) do not
        # send Fetch Metadata; a browser's cross-site mutation is never accepted.
        if fetch_site == "cross-site" or (fetch_site == "same-site" and not origin):
            raise HttpError(403, "cross_origin", "Cross-origin requests are not accepted.")
        if not origin:
            return
        actual = config.origin_tuple(origin)
        configured = config.origin_tuple(config.PUBLIC_BASE_URL)
        host_origin = config.origin_tuple(f"{actual[0]}://{headers.get('Host', '')}") if actual else None
        if (actual is None or host_origin != actual
                or (configured is not None and actual[0] != configured[0])
                or (config.is_public() and actual != configured)):
            raise HttpError(403, "cross_origin", "Cross-origin requests are not accepted.")

    def _limit(self, limits, code="rate_limited", message="Too many requests. Wait and try again.") -> None:
        retry = self.rate_limiter.reserve(limits)
        if retry:
            raise HttpError(429, code, message, {"Retry-After": str(retry)})

    def _check_abuse(self, method: str, path: str, remote_ip: str) -> None:
        segments = [p for p in path.strip("/").split("/") if p]
        if segments[:2] == ["api", "super-admin"]:
            self._limit([("platform-api", remote_ip, 120, 60)])
        if segments[:2] == ["api", "public"]:
            self._limit([("public", remote_ip, 300, 60)])
            action = segments[4] if len(segments) >= 5 and segments[2] == "shops" else ""
            if method == "POST" and action == "drafts":
                self._limit([("draft-creation", remote_ip, 50, 600)])
            elif method == "POST" and segments[5:] == ["parts"]:
                self._limit([("upload-part", remote_ip, 600, 300)])
            elif method == "POST" and action == "documents":
                self._limit([("upload", remote_ip, 100, 300)])
            elif method == "POST" and action == "orders":
                self._limit([("public-checkout", remote_ip, 60, 300)])
        if segments == ["api", "agent", "pair"] and method == "POST":
            self._limit([("pair", remote_ip, 20, 900)])
        if segments == ["api", "payments", "razorpay", "verify"] and method == "POST":
            self._limit([("payment-verification", remote_ip, 60, 300)])

    @staticmethod
    def _json(body: bytes) -> dict:
        try:
            def reject_constant(_constant):
                raise ValueError("Non-finite JSON number")
            value = json.loads(body or b"{}", parse_constant=reject_constant)
            # Disallow unpaired Unicode surrogates (SQLite and UTF-8 JSON cannot
            # store them). Walk non-recursively so validation has a bounded stack.
            pending = [value]
            while pending:
                item = pending.pop()
                if isinstance(item, str):
                    item.encode("utf-8")
                elif isinstance(item, dict):
                    pending.extend(item.keys())
                    pending.extend(item.values())
                elif isinstance(item, list):
                    pending.extend(item)
                elif isinstance(item, float) and not math.isfinite(item):
                    raise ValueError("Non-finite JSON number")
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise HttpError(400, "invalid_json", "Request body must be valid JSON.") from exc
        if not isinstance(value, dict):
            raise HttpError(400, "invalid_json", "Request body must be a JSON object.")
        return value

    @staticmethod
    def _cookie(headers, name: str) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get("Cookie", ""))
            return cookie[name].value if name in cookie else None
        except Exception:
            return None

    def _user(self, conn: sqlite3.Connection, headers) -> dict:
        user = session_user(conn, self._cookie(headers, "smx_session"))
        if not user:
            raise HttpError(401, "authentication_required", "Sign in to continue.")
        return user

    def _shop_context(self, conn: sqlite3.Connection, headers, permission: str | None = None) -> tuple[dict, dict, dict]:
        user = self._user(conn, headers)
        slug = headers.get("X-Shop-Slug", "").strip()
        if slug:
            shop_row = conn.execute("SELECT * FROM shops WHERE slug = ?", (slug,)).fetchone()
        else:
            shop_row = conn.execute(
                "SELECT s.* FROM shops s JOIN shop_members m ON m.shop_id = s.id "
                "WHERE m.user_id = ? AND m.is_active = 1 AND s.status = 'active' ORDER BY m.created_at LIMIT 1", (user["id"],)
            ).fetchone()
        if not shop_row:
            raise HttpError(404, "shop_not_found", "Shop not found for this account.")
        shop = dict(shop_row)
        member = membership(conn, user["id"], shop["id"])
        if user["global_role"] != "super_admin" and not member:
            raise HttpError(403, "shop_access_denied", "You do not have access to this shop.")
        if shop["status"] != "active" and user["global_role"] != "super_admin":
            raise HttpError(403, "shop_suspended", "This shop account is suspended.")
        if permission:
            if not has_permission(user, member, permission):
                raise HttpError(403, "permission_denied", "You do not have permission for this action.")
        if user["global_role"] == "super_admin" and member is None:
            member = {"role": "owner", "permissions": {}}
        return user, shop, member

    def _csrf(self, user: dict, headers) -> None:
        submitted = headers.get("X-CSRF-Token")
        if (not csrf_valid(user, submitted)
                or not safe_equal(submitted or "", self._cookie(headers, "smx_csrf") or "")):
            raise HttpError(403, "csrf_failed", "Refresh the dashboard and try again.")

    def _incoming_files(self, conn, draft: dict, headers, body: bytes) -> list[tuple[str, bytes]]:
        """Files from a form, or one large file whose pieces have already arrived."""
        if headers.get("Content-Type", "").partition(";")[0].strip().lower() != "application/json":
            return multipart_files(headers.get("Content-Type", ""), body)
        payload = self._json(body)
        upload, name, parts = payload.get("upload_id"), payload.get("name"), payload.get("parts")
        if not isinstance(upload, str) or not isinstance(name, str) or not isinstance(parts, int):
            raise HttpError(400, "invalid_upload", "This upload is incomplete. Try again.")
        rows = conn.execute("SELECT part, content FROM upload_parts WHERE draft_id = ? AND upload_id = ? ORDER BY part",
                            (draft["id"], upload)).fetchall()
        if not rows or [row["part"] for row in rows] != list(range(parts)):
            raise HttpError(409, "upload_incomplete", "Part of this file did not arrive. Try again.")
        conn.execute("DELETE FROM upload_parts WHERE draft_id = ?", (draft["id"],))
        return [(name, b"".join(bytes(row["content"]) for row in rows))]

    def _upload_part(self, conn, slug: str, headers, body: bytes, query) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        draft = find_draft(conn, shop["id"], headers.get("X-Order-Draft", "")) if shop else None
        if not draft:
            raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
        upload, part = query.get("upload", [""])[0], query.get("part", [""])[0]
        if not re.fullmatch(r"[a-f0-9-]{36}", upload) or not re.fullmatch(r"[0-9]{1,2}", part) or not body:
            raise HttpError(400, "invalid_upload", "This upload is incomplete. Try again.")
        limit = min(shop_settings(conn, shop["id"])["general"]["max_file_bytes"], 30 * 1024 ** 2)
        with atomic(conn):
            # One file at a time in each draft, so abandoned pieces cannot pile up.
            conn.execute("DELETE FROM upload_parts WHERE draft_id = ? AND (upload_id != ? OR part = ?)", (draft["id"], upload, int(part)))
            held = conn.execute("SELECT coalesce(sum(length(content)), 0) FROM upload_parts WHERE draft_id = ?", (draft["id"],)).fetchone()[0]
            if held + len(body) > limit:
                raise HttpError(413, "file_too_large", "This file is larger than the shop's upload limit.")
            conn.execute("INSERT INTO upload_parts(draft_id, upload_id, part, content) VALUES (?, ?, ?, ?)", (draft["id"], upload, int(part), body))
        return json_response(201, {"received": int(part)})

    @staticmethod
    def _ranged(headers, response: Response) -> Response:
        """Serve one piece of a file, for hosts that limit the size of a response."""
        wanted = re.fullmatch(r"bytes=([0-9]{1,10})-([0-9]{1,10})", headers.get("Range", "") or "")
        if response.status != 200 or response.headers.get("Accept-Ranges") != "bytes" or not wanted:
            return response
        total, start, end = len(response.body), int(wanted[1]), int(wanted[2])
        if start >= total or end < start:
            return json_response(416, {"error": {"code": "invalid_range", "message": "That part of the file does not exist."}})
        piece = response.body[start:end + 1]
        return Response(206, piece, response.content_type,
                        {**response.headers, "Content-Range": f"bytes {start}-{start + len(piece) - 1}/{total}"})

    def _api(self, conn, method, path, query, headers, body, remote_ip) -> Response:
        if path == "/api/maintenance" and method == "GET":
            # Safe for anyone to call: it only removes files that are already due, once a day.
            if not self.rate_limiter.reserve([("maintenance", "daily", 1, 20 * 3600)]):
                from .retention import cleanup_expired
                cleanup_expired(conn)
            return json_response(200, {"status": "ok"})
        segments = [part for part in path.strip("/").split("/") if part]
        if segments == ["api", "health"] and method == "GET":
            return json_response(200, {"status": "ok", "configured": bool(conn.execute("SELECT 1 FROM shops LIMIT 1").fetchone())})
        if segments == ["api", "health", "ready"] and method == "GET":
            if self.is_draining:
                return json_response(503, {"status": "draining", "ready": False})
            conn.execute("SELECT 1").fetchone()
            cache_ok, cache_mode = CACHE.ping()
            return json_response(200, {
                "status": "ready", "ready": True,
                "cache": {"backend": cache_mode, "ok": cache_ok},
                "db_pool": pool_stats(),
                "jobs_queued": queue_depth(),
            })
        if segments == ["api", "metrics"] and method == "GET":
            return self._metrics_response(conn, headers, query, remote_ip)
        if segments == ["api", "public", "default-shop"] and method == "GET":
            return self._default_shop(conn)
        if len(segments) == 4 and segments[:3] == ["api", "public", "shops"] and method == "GET":
            return self._public_shop(conn, segments[3])
        if len(segments) == 5 and segments[:3] == ["api", "public", "shops"]:
            slug, action = segments[3], segments[4]
            if action == "drafts" and method == "POST":
                return self._create_draft(conn, slug, headers)
            if action == "documents" and method == "POST":
                return self._upload_documents(conn, slug, headers, body)
            if action == "documents" and method == "GET":
                shop = conn.execute("SELECT id, status FROM shops WHERE slug = ?", (slug,)).fetchone()
                if not shop:
                    raise HttpError(404, "shop_not_found", "Shop not found.")
                token = headers.get("X-Order-Draft", "")
                if token.isascii() and 32 <= len(token) <= 128:
                    # Checkout uses the original secret as the tracking bearer. A
                    # lost response / browser reload may therefore recover an
                    # already-placed ticket even after draft retention or suspension.
                    placed = conn.execute(
                        "SELECT ticket FROM orders WHERE shop_id = ? AND tracking_token_hash = ? LIMIT 2",
                        (shop["id"], digest(token)),
                    ).fetchall()
                    if len(placed) > 1:
                        # Legacy duplicate orders must never silently restore the wrong ticket.
                        raise HttpError(409, "order_recovery_ambiguous", "More than one ticket matches this session. Contact the shop for your ticket.")
                    if placed:
                        recovered = tracking_order(conn, shop["id"], placed[0]["ticket"], token)
                        if recovered:
                            recovered["upi"] = upi_request(conn, shop["id"], recovered)
                            recovered["queue"] = shop_queue_snapshot(conn, shop["id"], order_id=recovered["id"])
                            return json_response(200, {"documents": [], "recovered_order": recovered})
                if shop["status"] != "active":
                    raise HttpError(404, "shop_not_found", "Shop not found.")
                draft = find_draft(conn, shop["id"], token)
                if not draft:
                    raise HttpError(404, "draft_not_found", "This upload session expired. Start a new order.")
                rows = conn.execute(
                    "SELECT id, original_name, mime_type, size_bytes, page_count, needs_review, settings_json "
                    "FROM documents WHERE shop_id = ? AND draft_id = ? AND order_id IS NULL ORDER BY created_at, id",
                    (shop["id"], draft["id"]),
                ).fetchall()
                documents = [{**dict(row), "settings": json.loads(row["settings_json"])} for row in rows]
                for document in documents:
                    document.pop("settings_json", None)
                return json_response(200, {"documents": documents})
            if action == "quote" and method == "POST":
                return self._quote(conn, slug, headers)
            if action == "orders" and method == "POST":
                return self._create_order(conn, slug, headers, body)
        if len(segments) == 6 and segments[:3] == ["api", "public", "shops"] and segments[4] == "documents":
            if segments[5] == "parts" and method == "POST":
                return self._upload_part(conn, segments[3], headers, body, query)
            if segments[5] and method == "DELETE":
                return self._delete_document(conn, segments[3], segments[5], headers)
        if len(segments) == 7 and segments[:3] == ["api", "public", "shops"] and segments[4] == "documents":
            if segments[6] == "preview" and method == "GET":
                self._limit([("layout-preview", remote_ip, 90, 60)])
                return self._preview_document(conn, segments[3], segments[5], headers, query)
            if segments[6] == "replace" and method == "POST":
                return self._replace_document(conn, segments[3], segments[5], headers, body)
        if len(segments) == 7 and segments[:3] == ["api", "public", "shops"] and segments[4] == "documents" and segments[6] == "settings" and method == "PATCH":
            return self._set_document_settings(conn, segments[3], segments[5], headers, body)
        if len(segments) == 6 and segments[:3] == ["api", "public", "shops"] and segments[4] == "orders":
            if segments[5] == "payment" and method == "POST":
                return self._create_payment(conn, segments[3], headers, body)
            if method == "GET":
                return self._track_order(conn, segments[3], segments[5], headers)
        if (len(segments) == 7 and segments[:3] == ["api", "public", "shops"] and segments[4] == "orders"
                and segments[6] in ("cancel", "upi-paid") and method == "POST"):
            return self._customer_order_action(conn, segments[3], segments[5], segments[6], headers, body)
        if len(segments) == 5 and segments[:3] == ["api", "public", "shops"] and segments[4] == "location-check" and method == "POST":
            self._limit([("location-check", remote_ip, 60, 60)])
            shop_row = conn.execute("SELECT id, name FROM shops WHERE slug = ? AND status = 'active'", (segments[3],)).fetchone()
            if not shop_row:
                raise HttpError(404, "shop_not_found", "Shop not found.")
            general = shop_settings(conn, shop_row["id"])["general"]
            payload = self._json(body)
            allowed, dist_m, radius_m = self._check_customer_geofence(general, shop_row["name"], payload)
            return json_response(200, {
                "enabled": bool(general.get("geofence_enabled", False) and general.get("shop_latitude") is not None),
                "allowed": allowed,
                "distance_meters": dist_m,
                "radius_meters": radius_m,
            })
        if len(segments) == 5 and segments[:3] == ["api", "public", "shops"] and segments[4] == "upi-webhook" and method == "POST":
            self._limit([("upi-webhook", remote_ip, 60, 60)])
            shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (segments[3],)).fetchone()
            if not shop:
                raise HttpError(404, "shop_not_found", "Shop not found.")
            signature = headers.get("X-UPI-Signature") or headers.get("X-Webhook-Signature") or ""
            try:
                outcome = verify_upi_webhook(conn, shop["id"], body, signature)
            except PermissionError as error:
                raise HttpError(403, "invalid_signature", str(error)) from error
            except ValueError as error:
                raise HttpError(422, "invalid_webhook", str(error)) from error
            if outcome.get("result") == "paid" and outcome.get("order_id"):
                try:
                    enqueue("prepare_order_pdfs", {"shop_id": shop["id"], "order_id": outcome["order_id"]},
                            shop_id=shop["id"], idempotency_key=f"prep:{outcome['order_id']}")
                except Exception:
                    pass
            return json_response(200, {"received": True, **outcome})
        if segments == ["api", "payments", "razorpay", "verify"] and method == "POST":
            return self._verify_payment(conn, headers, body)
        if segments == ["api", "webhooks", "razorpay"] and method == "POST":
            result = process_webhook(conn, body, headers.get("X-Razorpay-Signature", ""),
                                     headers.get("X-Razorpay-Event-Id"))
            if result == "paid":
                try:
                    event = json.loads(body)
                    prov_order_id = event.get("payload", {}).get("payment", {}).get("entity", {}).get("order_id")
                    if isinstance(prov_order_id, str) and prov_order_id:
                        row = conn.execute("SELECT shop_id, order_id FROM payments WHERE provider_order_id = ?", (prov_order_id,)).fetchone()
                        if row:
                            enqueue("prepare_order_pdfs", {"shop_id": row["shop_id"], "order_id": row["order_id"]},
                                    shop_id=row["shop_id"], idempotency_key=f"prep:{row['order_id']}")
                except Exception:
                    pass
            return json_response(200, {"received": True, "result": result})
        if segments[:2] == ["api", "auth"]:
            return self._auth_routes(conn, segments[2:], method, headers, body, remote_ip)
        if segments == ["api", "agent", "pair"] and method == "POST":
            return self._pair_agent(conn, body)
        if segments[:2] == ["api", "agent"]:
            return self._agent_routes(conn, segments[2:], method, headers, body)
        if segments[:2] == ["api", "admin"]:
            return self._admin_routes(conn, segments[2:], method, query, headers, body)
        if segments[:2] == ["api", "super-admin"]:
            return self._super_admin_routes(conn, segments[2:], method, query, headers, body)
        raise HttpError(404, "not_found", "This API route was not found.")

    def _metrics_response(self, conn, headers, query: dict, remote_ip: str) -> Response:
        auth = headers.get("Authorization", "")
        bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
        token_ok = bool(config.METRICS_TOKEN and bearer and safe_equal(bearer, config.METRICS_TOKEN))
        loopback = remote_ip in ("127.0.0.1", "::1", "localhost")
        if not loopback and not token_ok:
            user = session_user(conn, self._cookie(headers, "smx_session"))
            if not user or user.get("global_role") != "super_admin":
                raise HttpError(403, "metrics_forbidden", "Metrics access requires authorization.")
        gauges = {"db_pool_in_use": pool_stats().get("in_use", 0), "jobs_queued": queue_depth()}
        accept = headers.get("Accept", "").lower()
        fmt = query.get("format", [""])[0].lower()
        if fmt == "prometheus" or "text/plain" in accept or "application/openmetrics-text" in accept:
            return Response(200, METRICS.prometheus(gauges).encode("utf-8"),
                            "text/plain; version=0.0.4; charset=utf-8", {"Cache-Control": "no-store"})
        return json_response(200, {**METRICS.snapshot(), "db_pool": pool_stats(), "jobs_queued": gauges["jobs_queued"]},
                             {"Cache-Control": "no-store"})

    def _default_shop(self, conn) -> Response:
        ver = CACHE.version("platform")
        cache_key = f"default_shop:v{ver}:{db_cache_stamp(conn)}"
        cached = CACHE.get_json(cache_key)
        if cached is not None:
            return json_response(cached["status"], cached["payload"])
        rows = conn.execute("SELECT slug, name FROM shops WHERE status = 'active' AND approved_at IS NOT NULL ORDER BY name").fetchall()
        if not rows:
            status, payload = 503, {"error": {"code": "setup_required", "message": "Initialize a shop to begin."}}
        elif len(rows) == 1:
            status, payload = 200, {"shop": dict(rows[0])}
        else:
            status, payload = 200, {"shops": [dict(row) for row in rows]}
        CACHE.set_json(cache_key, {"status": status, "payload": payload}, ttl_seconds=60)
        return json_response(status, payload)

    def _public_shop(self, conn, slug: str) -> Response:
        ver_p = CACHE.version("platform")
        cache_key = (
            f"public_shop_cfg:{slug}:vp{ver_p}:{db_cache_stamp(conn)}:{'p' if config.is_public() else 'l'}:"
            f"{'o' if config.online_checkout_allowed(slug) else 'x'}:{config.ENV.lower()}:{config.MAX_REQUEST_BYTES}"
        )
        cfg = CACHE.get_json(cache_key)
        if cfg is None:
            row = conn.execute("SELECT * FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
            if not row:
                raise HttpError(404, "shop_not_found", "Shop not found.")
            shop = dict(row)
            settings = shop_settings(conn, shop["id"])
            general, pricing, profile = settings["general"], settings["pricing"], settings["profile"]
            formats = general.get("formats", [])
            if config.is_public():
                formats = [item for item in formats if item in ("pdf", "jpg", "jpeg", "png")]
            enabled_sizes = general.get("enabled_paper_sizes", [])
            cfg = {
                "id": shop["id"],
                "service_available": bool(profile.get("service_available", True)),
                "shop": {
                    "slug": shop["slug"], "name": shop["name"], "profile": profile,
                    "formats": formats, "max_file_bytes": min(general.get("max_file_bytes", 30 * 1024 ** 2), 30 * 1024 ** 2, max(0, config.MAX_REQUEST_BYTES - min(64 * 1024, config.MAX_REQUEST_BYTES // 4))),
                    "max_files": general.get("max_files"), "paper_sizes": enabled_sizes,
                    "add_ons": general.get("enabled_add_ons", []),
                    "add_on_prices_paise": {service: pricing.get(f"{service}_per_copy_paise", 0)
                                            for service in ("binding", "stapling") if service in general.get("enabled_add_ons", [])},
                    "approved": bool(shop["approved_at"]), "trial": config.ENV.lower() == "trial",
                    "pricing_ready": self._pricing_ready(settings), "cash_allowed": general.get("cash_allowed", False),
                    "upi_available": bool(general.get("upi_id")),
                    "require_upi_reference": bool(general.get("require_upi_reference", False)),
                    "online_payment_available": config.online_checkout_allowed(shop["slug"]),
                    "geofence": {
                        "enabled": bool(general.get("geofence_enabled", False)),
                        "radius_meters": int(general.get("geofence_radius_meters", 100)),
                        "configured": general.get("shop_latitude") is not None and general.get("shop_longitude") is not None,
                    },
                },
            }
            CACHE.set_json(cache_key, cfg, ttl_seconds=30)
        shop_id = cfg["id"]
        payload = {
            "shop": {
                **cfg["shop"],
                "available": cfg["service_available"] and accepting_orders(conn, shop_id),
                "queue": shop_queue_snapshot(conn, shop_id),
            }
        }
        # A CDN may answer for a few seconds, so a rush on one shop does not reach the database.
        return json_response(200, payload, {"Cache-Control": "public, max-age=0, s-maxage=5"})

    @staticmethod
    def _pricing_ready(settings: dict) -> bool:
        sizes, rates = settings["general"].get("enabled_paper_sizes", []), settings["pricing"].get("rates", {})
        required = ("bw_simplex_per_side", "bw_duplex_per_sheet", "color_simplex_per_side", "color_duplex_per_sheet")
        return bool(sizes) and all(isinstance(rates.get(size), dict)
                                   and all(isinstance(rates[size].get(key), int) for key in required) for size in sizes)

    def _create_draft(self, conn, slug: str, headers) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        key = headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
            raise HttpError(400, "idempotency_required", "A valid upload session key is required.")
        with atomic(conn):
            if (not shop_settings(conn, shop["id"])["profile"].get("service_available", True)
                    or not accepting_orders(conn, shop["id"])):
                raise HttpError(409, "shop_unavailable", "The shop is not accepting new orders.")
            active = conn.execute(
                "SELECT count(*) FROM drafts d WHERE d.shop_id = ? AND d.expires_at > ? "
                "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.shop_id = d.shop_id "
                "AND o.tracking_token_hash = d.token_hash)", (shop["id"], now_iso())
            ).fetchone()[0]
            if active >= config.MAX_ACTIVE_DRAFTS_PER_SHOP:
                raise HttpError(503, "shop_busy", "This shop has too many active upload sessions. Try again later.",
                                {"Retry-After": "60"})
            draft, token = create_draft(conn, shop["id"], key)
        return json_response(201, {"draft": draft, "token": token})

    def _upload_documents(self, conn, slug: str, headers, body: bytes) -> Response:
        shop_row = conn.execute("SELECT * FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop_row:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        shop = dict(shop_row)
        token = headers.get("X-Order-Draft", "")
        with atomic(conn):
            draft = find_draft(conn, shop["id"], token)
            if not draft:
                raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
            settings = shop_settings(conn, shop["id"])
            if not settings["profile"].get("service_available", True):
                raise HttpError(409, "shop_unavailable", "The shop is not accepting new uploads.")
            incoming = self._incoming_files(conn, draft, headers, body)
            existing_count = conn.execute("SELECT count(*) FROM documents WHERE shop_id = ? AND draft_id = ?",
                                          (shop["id"], draft["id"])).fetchone()[0]
            if existing_count + len(incoming) > settings["general"].get("max_files", 10):
                raise HttpError(413, "too_many_files", "This shop's file limit has been reached.")
            stored_bytes = conn.execute(
                "SELECT coalesce(sum(size_bytes), 0) FROM documents WHERE shop_id = ? "
                "AND storage_name NOT LIKE 'expired-%'", (shop["id"],)
            ).fetchone()[0]
            if stored_bytes + sum(len(data) for _, data in incoming) > config.MAX_SHOP_STORAGE_BYTES:
                raise HttpError(507, "shop_storage_full", "This shop's document storage is full. Contact the shop before trying again.")
            created = []
            try:
                for filename, data in incoming:
                    created.append(add_document(conn, shop["id"], draft["id"], filename, data, settings))
                    # Office conversion can enlarge a file; verify the persisted size too.
                    actual = conn.execute(
                        "SELECT coalesce(sum(size_bytes), 0) FROM documents WHERE shop_id = ? "
                        "AND storage_name NOT LIKE 'expired-%'", (shop["id"],)
                    ).fetchone()[0]
                    if actual > config.MAX_SHOP_STORAGE_BYTES:
                        raise HttpError(507, "shop_storage_full", "This shop's document storage is full.")
            except Exception:
                for document in created:
                    try:
                        document_path(shop["id"], document["_storage_name"]).unlink(missing_ok=True)
                    except (FileNotFoundError, ValueError):
                        pass
                raise
        for document in created:
            document.pop("_storage_name", None)
        return json_response(201, {"documents": created})

    def _preview_document(self, conn, slug, document_id, headers, query):
        from . import layout
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        draft = find_draft(conn, shop["id"], headers.get("X-Order-Draft", "")) if shop else None
        if not draft:
            raise HttpError(401, "draft_expired", "This upload session expired. Upload your document again.")
        doc = conn.execute("SELECT * FROM documents WHERE shop_id = ? AND draft_id = ? AND id = ? AND order_id IS NULL",
                           (shop["id"], draft["id"], document_id)).fetchone()
        if not doc:
            raise HttpError(404, "document_not_found", "Document not found in this upload session.")
        if doc["needs_review"]:
            raise HttpError(409, "review_required", "The shop must verify this document before previewing it.")
        page_arg = query.get("page", ["1"])[0]
        if not re.fullmatch(r"[1-9][0-9]{0,3}", page_arg):
            raise ValueError("Invalid preview side.")
        try:
            path = document_path(shop["id"], doc["storage_name"])
        except (OSError, ValueError):
            raise HttpError(410, "document_unavailable", "This private document is no longer available.")
        settings = json.loads(doc["settings_json"])
        # Copies, sides and finishing do not change the picture. A replaced file gets a new storage name.
        picture_key_json = json.dumps(
            {key: value for key, value in settings.items() if key not in ("copies", "sides", "add_ons")},
            sort_keys=True,
        )
        picture = (doc["storage_name"], doc["page_count"], int(page_arg), picture_key_json)
        content, count = self.previews.get(picture) or self.previews.keep(
            picture, layout.render_document(path, settings, doc["page_count"], int(page_arg)),
        )
        accept = headers.get("Accept", "").lower()
        if "image/webp" in accept:
            webp_key = f"preview_webp:v2:{shop['id']}:{doc['storage_name']}:{digest(picture_key_json)[:16]}:p{page_arg}"
            webp = CACHE.get_bytes(webp_key)
            if webp is None:
                webp = layout.png_to_webp(content)
                CACHE.set_bytes(webp_key, webp, ttl_seconds=600)
            return Response(200, webp, "image/webp", {
                "Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin",
                "Vary": "Accept", "X-Preview-Pages": str(count),
            })
        return Response(200, content, "image/png", {
            "Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin",
            "Vary": "Accept", "X-Preview-Pages": str(count),
        })

    def _replace_document(self, conn, slug, document_id, headers, body):
        created = None
        old_path = None
        try:
            with atomic(conn):
                shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
                draft = find_draft(conn, shop["id"], headers.get("X-Order-Draft", "")) if shop else None
                if not draft:
                    raise HttpError(401, "draft_expired", "This upload session expired.")
                settings = shop_settings(conn, shop["id"])
                if not settings["profile"].get("service_available", True):
                    raise HttpError(409, "shop_unavailable", "The shop is not accepting new uploads.")
                old = conn.execute("SELECT * FROM documents WHERE shop_id = ? AND draft_id = ? AND id = ? AND order_id IS NULL",
                                   (shop["id"], draft["id"], document_id)).fetchone()
                if not old:
                    raise HttpError(404, "document_not_found", "Document not found in this upload session.")
                files = self._incoming_files(conn, draft, headers, body)
                if len(files) != 1:
                    raise ValueError("Choose exactly one replacement file.")
                try:
                    old_path = document_path(shop["id"], old["storage_name"])
                except (OSError, ValueError):
                    pass
                # Delete metadata transactionally so add_document checks the actual
                # net count/quotas and rolls back the old row on any validation error.
                conn.execute("DELETE FROM documents WHERE shop_id = ? AND draft_id = ? AND id = ? AND order_id IS NULL",
                             (shop["id"], draft["id"], document_id))
                created = add_document(conn, shop["id"], draft["id"], *files[0], settings)
        except Exception:
            if created:
                try:
                    document_path(shop["id"], created["_storage_name"]).unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
            raise
        if old_path:
            try:
                old_path.unlink(missing_ok=True)
            except OSError:
                LOGGER.warning("Replaced draft file requires storage cleanup")
        created.pop("_storage_name", None)
        return json_response(200, {"document": created})

    @staticmethod
    def _prepared_document(path, doc):
        from .layout import render_document
        ready = None
        if config.DATABASE_URL:
            # Pieces of one download must come from the same rendering. The copy has
            # no document record, so the daily cleanup removes it.
            from .documents import DatabaseFile
            ready = DatabaseFile(path.shop_id, digest(f"{path.name}:{doc['settings_json']}")[:32] + ".pdf")
        shop_id = getattr(path, "shop_id", "") or doc["shop_id"]
        prep_key = f"prepared:{shop_id}:{doc['id']}:{digest(doc['settings_json'])[:16]}"
        if ready is not None and ready.is_file():
            content = ready.read_bytes()
        elif not config.DATABASE_URL and (cached_pdf := CACHE.get_bytes(prep_key)) is not None:
            content = cached_pdf
        else:
            content, _ = render_document(path, json.loads(doc["settings_json"]), doc["page_count"])
            if ready is not None and len(content) > config.TRANSFER_CHUNK_BYTES:
                ready.write_bytes(content)
            elif not config.DATABASE_URL and len(content) <= 8 * 1024 * 1024:
                CACHE.set_bytes(prep_key, content, ttl_seconds=900)
        return Application._document_response(content, {"mime_type": "application/pdf",
                      "original_name": Path(doc["original_name"]).stem + "-print.pdf"})

    def _quote(self, conn, slug: str, headers) -> Response:
        shop_row = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop_row:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        draft = find_draft(conn, shop_row["id"], headers.get("X-Order-Draft", ""))
        if not draft:
            raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
        return json_response(200, {"quote": quote_draft(conn, shop_row["id"], draft["id"], shop_settings(conn, shop_row["id"]))})

    def _set_document_settings(self, conn, slug: str, document_id: str, headers, body: bytes) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        token = headers.get("X-Order-Draft", "")
        draft = find_draft(conn, shop["id"], token)
        if not draft:
            raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
        payload = self._json(body)
        settings = payload.get("settings", {})
        with atomic(conn):
            updated = update_document_settings(conn, shop["id"], draft["id"], document_id, settings,
                                               shop_settings(conn, shop["id"]))
            quote = quote_draft(conn, shop["id"], draft["id"], shop_settings(conn, shop["id"]))
        return json_response(200, {"settings": updated, "quote": quote})

    def _delete_document(self, conn, slug: str, document_id: str, headers) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        draft = find_draft(conn, shop["id"], headers.get("X-Order-Draft", ""))
        if not draft:
            raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
        with atomic(conn):
            row = conn.execute("SELECT storage_name FROM documents WHERE shop_id = ? AND draft_id = ? "
                               "AND id = ? AND order_id IS NULL",
                               (shop["id"], draft["id"], document_id)).fetchone()
            if not row:
                raise HttpError(404, "document_not_found", "Document not found in this upload session.")
            try:
                path = document_path(shop["id"], row["storage_name"])
            except (FileNotFoundError, ValueError):
                path = None
            conn.execute("DELETE FROM documents WHERE shop_id = ? AND draft_id = ? AND id = ? AND order_id IS NULL",
                         (shop["id"], draft["id"], document_id))
        # The metadata can no longer be used to attach the file to an order.
        if path:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                LOGGER.warning("Detached draft file could not be deleted; storage cleanup required")
        return json_response(200, {"deleted": True})

    def _create_order(self, conn, slug: str, headers, body: bytes) -> Response:
        shop_row = conn.execute("SELECT * FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop_row:
            raise HttpError(404, "shop_not_found", "Shop not found.")
        shop = dict(shop_row)
        token, key = headers.get("X-Order-Draft", ""), headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
            raise HttpError(400, "idempotency_required", "A valid order request key is required.")
        payload = self._json(body)
        name, phone, method = payload.get("customer_name", ""), payload.get("customer_phone", ""), payload.get("payment_method", "")
        if not isinstance(name, str) or len(name) > 120 or not isinstance(phone, str) or len(phone) > 32:
            raise HttpError(400, "invalid_customer", "Customer details are invalid.")
        if not isinstance(method, str) or method not in ("review", "counter", "upi", "razorpay"):
            raise HttpError(400, "invalid_payment_method", "Choose an available payment method.")
        with atomic(conn):
            draft = find_draft(conn, shop["id"], token)
            existing_order = conn.execute(
                "SELECT source_draft_id FROM orders WHERE shop_id = ? AND idempotency_key = ? "
                "AND tracking_token_hash = ?", (shop["id"], key, digest(token))
            ).fetchone()
            if not draft and existing_order:
                # An expired/pruned draft authorizes ONLY an exact idempotent replay,
                # never a new checkout. The core validates the original request hash.
                row = conn.execute("SELECT id, shop_id, token_hash FROM drafts WHERE shop_id = ? AND token_hash = ?",
                                   (shop["id"], digest(token))).fetchone()
                if row:
                    draft = dict(row)
                elif existing_order["source_draft_id"]:
                    draft = {"id": existing_order["source_draft_id"], "shop_id": shop["id"], "token_hash": digest(token)}
            if not draft:
                raise HttpError(401, "draft_expired", "This upload session has expired. Start a new order.")
            current_settings = shop_settings(conn, shop["id"])
            if not existing_order and current_settings["general"].get("geofence_enabled"):
                allowed, dist_m, radius_m = self._check_customer_geofence(
                    current_settings["general"], shop["name"], payload.get("customer_location"),
                )
                if not allowed:
                    raise HttpError(
                        403,
                        "outside_shop_radius",
                        f"You are {dist_m}m away from {shop['name']}. This shop is currently busy and accepts requests only within {radius_m}m of the counter.",
                    )
            from .orders import QuoteChangedError
            try:
                order, tracking_token, replay = create_order(
                    conn, shop, draft, token, name, phone, method, key, current_settings,
                    accepted_total_paise=payload.get("accepted_total_paise"), quote_revision=payload.get("quote_revision"),
                )
            except QuoteChangedError as exc:
                raise HttpError(409, "quote_changed", str(exc)) from exc
            order["upi"] = upi_request(conn, shop["id"], order)
        if not replay:
            invalidate_shop(shop["id"])
        order["queue"] = shop_queue_snapshot(conn, shop["id"], order_id=order["id"])
        return json_response(200 if replay else 201, {
            "order": order,
            "tracking_url": f"/track?shop={shop['slug']}&ticket={order['ticket']}#{tracking_token}",
            "tracking_token": tracking_token,
        })

    def _track_order(self, conn, slug: str, ticket: str, headers) -> Response:
        # Existing customers can securely track past orders even if new ordering is suspended.
        shop = conn.execute("SELECT id FROM shops WHERE slug = ?", (slug,)).fetchone()
        if not shop:
            raise HttpError(404, "order_not_found", "Order not found.")
        order = tracking_order(conn, shop["id"], ticket, headers.get("X-Tracking-Token", ""))
        if not order:
            raise HttpError(404, "order_not_found", "Order not found.")
        order["upi"] = upi_request(conn, shop["id"], order)
        order["queue"] = shop_queue_snapshot(conn, shop["id"], order_id=order["id"])
        return json_response(200, {"order": order})

    def _customer_order_action(self, conn, slug, ticket, action, headers, body) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ?", (slug,)).fetchone()
        token = headers.get("X-Tracking-Token", "")
        if not shop or not tracking_order(conn, shop["id"], ticket, token):
            raise HttpError(404, "order_not_found", "Order not found.")
        if action == "cancel":
            cancel_by_customer(conn, shop["id"], ticket, token)
        else:
            report_upi_payment(conn, shop["id"], ticket, token, self._json(body).get("reference", ""))
        invalidate_shop(shop["id"])
        return self._track_order(conn, slug, ticket, headers)

    def _create_payment(self, conn, slug: str, headers, body: bytes) -> Response:
        shop = conn.execute("SELECT id FROM shops WHERE slug = ? AND status = 'active'", (slug,)).fetchone()
        if not shop:
            raise HttpError(404, "order_not_found", "Order not found.")
        if not config.online_checkout_allowed(slug):
            raise HttpError(409, "online_payment_unavailable", "Online payments are not enabled for this shop.")
        payload = self._json(body)
        order_id = payload.get("order_id", "")
        if not isinstance(order_id, str) or not order_id or len(order_id) > 128:
            raise HttpError(400, "invalid_order", "Order reference is invalid.")
        key = headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
            raise HttpError(400, "idempotency_required", "A valid payment request key is required.")
        payment = create_razorpay_attempt(conn, shop["id"], order_id, headers.get("X-Tracking-Token", ""), key)
        return json_response(201, {"payment": payment})

    def _verify_payment(self, conn, headers, body) -> Response:
        payload = self._json(body)
        order_id = payload.get("order_id", "")
        shop_slug = payload.get("shop", "")
        if not isinstance(order_id, str) or not isinstance(shop_slug, str) or not order_id or len(order_id) > 128 or len(shop_slug) > 60:
            raise HttpError(400, "invalid_order", "Order reference is invalid.")
        shop = conn.execute("SELECT id FROM shops WHERE slug = ?", (shop_slug,)).fetchone()
        if not shop:
            raise HttpError(404, "order_not_found", "Order not found.")
        result = verify_callback(conn, shop["id"], order_id, headers.get("X-Tracking-Token", ""),
                                 payload.get("razorpay_order_id", ""), payload.get("razorpay_payment_id", ""),
                                 payload.get("razorpay_signature", ""))
        if result.get("payment_status") == "paid":
            invalidate_shop(shop["id"])
            try:
                enqueue("prepare_order_pdfs", {"shop_id": shop["id"], "order_id": order_id},
                        shop_id=shop["id"], idempotency_key=f"prep:{order_id}")
            except Exception:
                pass
        return json_response(200, {"payment": result})

    def _auth_routes(self, conn, segments, method, headers, body, remote_ip) -> Response:
        if segments == ["login"] and method == "POST":
            payload = self._json(body)
            email, password = payload.get("email", ""), payload.get("password", "")
            if (not isinstance(email, str) or not isinstance(password, str)
                    or len(email) > 254 or len(password) > 256):
                raise HttpError(400, "invalid_login", "Email and password are required.")
            account_key = digest(email.strip().lower())
            self._limit([
                ("login-ip", remote_ip, LOGIN_IP_LIMIT, LOGIN_WINDOW_SECONDS),
                ("login-account", account_key, LOGIN_ACCOUNT_LIMIT, LOGIN_WINDOW_SECONDS),
            ], "login_rate_limited", "Too many sign-in attempts. Wait and try again.")
            if not self.auth_slots.acquire(blocking=False):
                raise HttpError(429, "login_busy", "Sign-in is temporarily busy. Please try again.", {"Retry-After": "3"})
            try:
                from .security import needs_password_upgrade
                user = authenticate(conn, email, password)
                upgraded_verifier = password_hash(password) if user and needs_password_upgrade(user["password_hash"]) else None
            finally:
                self.auth_slots.release()
            if not user:
                with atomic(conn):
                    log_action(conn, None, None, "auth.login_failed", "user", account_key, {"reason": "invalid_credentials"})
                raise HttpError(401, "invalid_login", "Email or password is incorrect.")
            # Wrong codes keep counting against the account limit above.
            if user["totp_enabled_at"]:
                if not payload.get("code"):
                    raise HttpError(401, "two_step_required", "Enter the 6-digit code from your authenticator app.")
                if not use_second_step(conn, user["id"], payload["code"]):
                    with atomic(conn):
                        log_action(conn, None, user["id"], "auth.login_failed", "user", user["id"], {"reason": "two_step_invalid"})
                    raise HttpError(401, "two_step_invalid", "That code did not work. Wait for a new one and try again.")
            self.rate_limiter.clear("login-account", account_key)
            with atomic(conn):
                # A user might have been disabled while the password verifier ran.
                active = conn.execute("SELECT disabled, password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
                if not active or active["disabled"] or not safe_equal(active["password_hash"], user["password_hash"]):
                    raise HttpError(401, "invalid_login", "Email or password is incorrect.")
                if upgraded_verifier:
                    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (upgraded_verifier, user["id"]))
                conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
                session = issue_session(conn, user["id"])
                log_action(conn, None, user["id"], "auth.login", "user", user["id"])
            return self._signed_in(200, user, session)
        if segments == ["signup"] and method == "POST":
            self._limit([("signup", remote_ip, 10, 3600), ("signup", "everyone", 100, 86400)], "signup_limited",
                        "Too many sign-ups right now. Please try again later.")
            details = check_sign_up(conn, payload := self._json(body))
            verifier = self._slow_hash(payload["password"])
            with atomic(conn):
                _, user_id = sign_up(conn, details, verifier)
                session = issue_session(conn, user_id)
            return self._signed_in(201, {"id": user_id, "email": details["email"], "name": details["owner_name"],
                                         "global_role": "shop_user"}, session)
        if segments == ["reset"] and method == "POST":
            self._limit([("password-reset", remote_ip, 20, LOGIN_WINDOW_SECONDS)])
            payload = self._json(body)
            invalid = HttpError(410, "reset_link_invalid", "This link has expired or was already used. Ask for a new one.")
            if not reset_user(conn, payload.get("token")):
                raise invalid
            verifier = self._slow_hash(payload.get("new_password"))
            if not finish_reset(conn, payload["token"], verifier):
                raise invalid
            return json_response(200, {"password_changed": True})
        if len(segments) == 2 and segments[0] == "two-step" and method == "POST":
            user = self._user(conn, headers)
            self._csrf(user, headers)
            self._limit([("two-step", user["id"], 10, LOGIN_WINDOW_SECONDS)])
            payload = self._json(body)
            current_token = self._cookie(headers, "smx_session")
            if segments[1] == "enable":
                recovery = enable_two_step(conn, user["id"], payload.get("code"))
                with atomic(conn):
                    new_session = rotate_session(conn, current_token, user["id"])
                return json_response(200, {"recovery_codes": recovery, "csrf_token": new_session[1]},
                                     self._session_cookies(new_session))
            if segments[1] in ("start", "disable"):
                verifier = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()[0]
                if not self._slow(verify_password, payload.get("password"), verifier):
                    raise HttpError(401, "invalid_password", "Your password is incorrect.")
                if segments[1] == "start":
                    return json_response(200, start_two_step(conn, user["id"]))
                if not use_second_step(conn, user["id"], payload.get("code")):
                    raise HttpError(401, "two_step_invalid", "That code did not work. Wait for a new one and try again.")
                with atomic(conn):
                    clear_two_step(conn, user["id"])
                    log_action(conn, None, user["id"], "auth.two_step_disabled", "user", user["id"])
                    new_session = rotate_session(conn, current_token, user["id"])
                return json_response(200, {"two_step": False, "csrf_token": new_session[1]},
                                     self._session_cookies(new_session))
        if segments == ["me"] and method == "GET":
            user = self._user(conn, headers)
            rows = conn.execute(
                "SELECT s.slug, s.name, s.status, m.role, m.permissions_json FROM shops s "
                "JOIN shop_members m ON m.shop_id = s.id WHERE m.user_id = ? AND m.is_active = 1 ORDER BY s.name", (user["id"],)
            ).fetchall()
            shops = [{"slug": row["slug"], "name": row["name"], "status": row["status"], "role": row["role"],
                      "permissions": json.loads(row["permissions_json"] or "{}")} for row in rows]
            two_step = conn.execute("SELECT totp_enabled_at FROM users WHERE id = ?", (user["id"],)).fetchone()[0]
            return json_response(200, {"user": {"id": user["id"], "email": user["email"], "name": user["name"],
                                                  "global_role": user["global_role"], "two_step": bool(two_step)}, "shops": shops,
                                 "csrf_token": self._csrf_for_session(conn, headers)})
        if segments == ["sessions"] and method == "GET":
            user = self._user(conn, headers)
            return json_response(200, {"sessions": list_user_sessions(conn, user["id"], self._cookie(headers, "smx_session"))})
        if segments == ["logout"] and method == "POST":
            user = self._user(conn, headers)
            self._csrf(user, headers)
            with atomic(conn):
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (digest(self._cookie(headers, "smx_session") or ""),))
            return json_response(200, {"signed_out": True}, self._clear_session_cookies())
        if segments == ["logout-all"] and method == "POST":
            user = self._user(conn, headers)
            self._csrf(user, headers)
            with atomic(conn):
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
                log_action(conn, None, user["id"], "auth.logout_all", "user", user["id"])
            return json_response(200, {"signed_out": True}, self._clear_session_cookies())
        if segments == ["change-password"] and method == "POST":
            user = self._user(conn, headers)
            self._csrf(user, headers)
            payload = self._json(body)
            current = payload.get("current_password")
            new = payload.get("new_password")
            if not isinstance(current, str) or not isinstance(new, str) or not 12 <= len(new) <= 256 or len(current) > 256:
                raise HttpError(400, "invalid_password", "Provide your current password and a new password of 12 to 256 characters.")
            if safe_equal(current, new):
                raise HttpError(400, "same_password", "Choose a different new password.")
            self._limit([
                ("password-change-ip", remote_ip, 20, LOGIN_WINDOW_SECONDS),
                ("password-change-account", user["id"], 5, LOGIN_WINDOW_SECONDS),
            ], "password_change_limited", "Too many password change attempts. Wait and try again.")
            if not self.auth_slots.acquire(blocking=False):
                raise HttpError(429, "login_busy", "Account service is temporarily busy. Please try again.", {"Retry-After": "3"})
            try:
                row = conn.execute("SELECT password_hash, disabled FROM users WHERE id = ?", (user["id"],)).fetchone()
                if not row or row["disabled"] or not verify_password(current, row["password_hash"]):
                    raise HttpError(401, "invalid_password", "Current password is incorrect.")
                verifier = password_hash(new)
            finally:
                self.auth_slots.release()
            with atomic(conn):
                # Verify the session and credential did not change while the KDF ran.
                refreshed = self._user(conn, headers)
                changed = conn.execute("UPDATE users SET password_hash = ? WHERE id = ? AND disabled = 0 "
                                       "AND password_hash = ?", (verifier, refreshed["id"], row["password_hash"])).rowcount
                if changed != 1:
                    raise HttpError(409, "password_changed", "Account credentials changed. Sign in again.")
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (refreshed["id"],))
                log_action(conn, None, refreshed["id"], "auth.password_changed", "user", refreshed["id"])
            return json_response(200, {"password_changed": True, "signed_out": True}, self._clear_session_cookies())
        raise HttpError(404, "not_found", "This authentication route was not found.")

    def _slow(self, function, *args):
        """Run memory-heavy password work without letting many run at once."""
        if not self.auth_slots.acquire(blocking=False):
            raise HttpError(429, "account_busy", "Account service is temporarily busy. Please try again.", {"Retry-After": "3"})
        try:
            return function(*args)
        finally:
            self.auth_slots.release()

    def _slow_hash(self, password) -> str:
        return self._slow(password_hash, password)

    @staticmethod
    def _session_cookies(session: tuple[str, str, str]) -> dict[str, list[str]]:
        token, csrf, _expiry = session
        attributes = f"Path=/; SameSite=Lax; Max-Age={SESSION_TTL_HOURS * 3600}" + ("; Secure" if config.SECURE_COOKIES else "")
        return {"Set-Cookie": [f"smx_session={token}; HttpOnly; {attributes}", f"smx_csrf={csrf}; {attributes}"]}

    @staticmethod
    def _clear_session_cookies() -> dict[str, list[str]]:
        secure = "; Secure" if config.SECURE_COOKIES else ""
        return {"Set-Cookie": [
            f"smx_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}",
            f"smx_csrf=; Path=/; SameSite=Lax; Max-Age=0{secure}",
        ]}

    @staticmethod
    def _signed_in(status: int, user: dict, session: tuple[str, str, str]) -> Response:
        _, csrf, expiry = session
        return json_response(status, {
            "user": {key: user[key] for key in ("id", "email", "name", "global_role")}, "csrf_token": csrf, "expires_at": expiry,
        }, Application._session_cookies(session))

    @staticmethod
    def _csrf_for_session(conn, headers) -> str:
        session = Application._cookie(headers, "smx_session")
        csrf = Application._cookie(headers, "smx_csrf")
        if not session or not csrf or not session.isascii() or not csrf.isascii() or len(csrf) > 128:
            return ""
        row = conn.execute("SELECT csrf_hash FROM sessions WHERE token_hash = ? AND expires_at > ?",
                           (digest(session), now_iso())).fetchone()
        return csrf if row and safe_equal(row["csrf_hash"], digest(csrf)) else ""

    def _pair_agent(self, conn, body) -> Response:
        payload = self._json(body)
        code, name = payload.get("pairing_code", ""), payload.get("device_name", "")
        if not isinstance(code, str) or not isinstance(name, str) or len(code) > 128 or not code.isascii():
            raise HttpError(400, "invalid_pairing", "Pairing code and device name are required.")
        with atomic(conn):
            result = pair_agent(conn, code, name)
        return json_response(201, {"agent": result})

    @staticmethod
    def _agent(conn, headers) -> dict:
        authorization = headers.get("Authorization", "")
        token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        agent = authenticate_agent(conn, token) if token.isascii() and 32 <= len(token) <= 128 else None
        if not agent:
            raise HttpError(401, "agent_authentication_required", "Pair this Print Agent again to continue.")
        if not conn.execute("SELECT 1 FROM shops WHERE id = ? AND status = 'active'", (agent["shop_id"],)).fetchone():
            raise HttpError(403, "shop_unavailable", "This shop is suspended.")
        return agent

    def _agent_routes(self, conn, segments, method, headers, body) -> Response:
        agent = self._agent(conn, headers)
        if segments == ["me"] and method == "GET":
            shop = conn.execute("SELECT slug, name FROM shops WHERE id = ? AND status = 'active'", (agent["shop_id"],)).fetchone()
            if not shop:
                raise HttpError(403, "shop_unavailable", "This shop is suspended.")
            return json_response(200, {"agent": {"id": agent["id"], "name": agent["name"]}, "shop": dict(shop)})
        if segments == ["heartbeat"] and method == "POST":
            payload = self._json(body)
            if (payload.get("last_error") is not None and not isinstance(payload.get("last_error"), str)
                    or payload.get("active_job_id") is not None and not isinstance(payload.get("active_job_id"), str)):
                raise HttpError(400, "invalid_heartbeat", "Print Agent heartbeat details are invalid.")
            with atomic(conn):
                agent = self._agent(conn, headers)
                scan_requested = update_heartbeat(
                    conn, agent, str(payload.get("version", "")), payload.get("printers", []),
                    payload.get("active_job_id"), payload.get("last_error"),
                )
            return json_response(200, {"received": True, "server_time": now_iso(), "scan_requested": scan_requested})
        if segments == ["jobs", "next"] and method == "GET":
            if not agent.get("last_heartbeat_at"):
                raise HttpError(409, "heartbeat_required", "Send printer discovery before polling for work.")
            with atomic(conn):
                agent = self._agent(conn, headers)
                refreshed = conn.execute("SELECT * FROM print_agents WHERE id = ? AND shop_id = ?", (agent["id"], agent["shop_id"])).fetchone()
                job = claim_next_job(conn, dict(refreshed), shop_settings(conn, agent["shop_id"]))
            return json_response(200, {"job": job})
        if len(segments) == 3 and segments[0] == "jobs" and segments[2] == "document" and method == "GET":
            with atomic(conn):
                agent = self._agent(conn, headers)
                document = agent_document(conn, agent, segments[1])
            if not document:
                raise HttpError(404, "document_not_found", "This document is not assigned to the agent.")
            if document["storage_name"].startswith("expired-"):
                raise HttpError(410, "document_expired", "This document expired under the shop retention policy.")
            try:
                path = document_path(document["shop_id"], document["storage_name"])
                content = path.read_bytes()
            except (OSError, ValueError) as error:
                raise HttpError(410, "document_unavailable", "This private document is no longer available.") from error
            if "pages_per_sheet" in json.loads(document["settings_json"]):
                return self._prepared_document(path, document)
            return self._document_response(content, document)
        if len(segments) == 3 and segments[0] == "jobs" and segments[2] == "report" and method == "POST":
            payload = self._json(body)
            with atomic(conn):
                agent = self._agent(conn, headers)
                job = report_job(conn, agent, segments[1], str(payload.get("state", "")),
                                 str(payload.get("detail", "")), payload.get("spooler_job_id"))
            return json_response(200, {"job": {"id": job["id"], "status": job["status"]}})
        if len(segments) == 3 and segments[0] == "jobs" and segments[2] == "state" and method == "GET":
            from .printing import agent_job_state
            with atomic(conn):
                agent = self._agent(conn, headers)
                job = agent_job_state(conn, agent, segments[1])
            if not job:
                raise HttpError(404, "job_not_found", "This job is not assigned to the agent.")
            return json_response(200, {"job": {"id": job["id"], "status": job["status"]}})
        raise HttpError(404, "not_found", "This Print Agent route was not found.")

    def _admin_context(self, conn, headers, permission: str | None = None):
        user, shop, member = self._shop_context(conn, headers, permission)
        return user, shop, shop_settings(conn, shop["id"])

    @staticmethod
    def _document_response(content: bytes, document: dict) -> Response:
        mime = document["mime_type"]
        if mime not in ("application/pdf", "image/jpeg", "image/png"):
            mime = "application/octet-stream"
        # Always download direct navigation. The authenticated staff UI can still
        # explicitly present a Blob preview. Never emit unescaped file names in headers.
        filename = quote(str(document["original_name"])[:120], safe="")
        return Response(200, content, mime, {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "private, no-store",
            "Cross-Origin-Resource-Policy": "same-origin",
        })

    @staticmethod
    def _page(query: dict, default: int, most: int = 250) -> tuple[int, int]:
        try:
            return (max(1, min(most, int(query.get("limit", [default])[0]))),
                    max(0, min(2**63 - 1, int(query.get("offset", [0])[0]))))
        except ValueError as exc:
            raise HttpError(400, "invalid_pagination", "Page size and offset must be whole numbers.") from exc

    @staticmethod
    def _order_list(conn, shop_id: str, query: dict) -> dict:
        clauses, values = ["o.shop_id = ?"], [shop_id]
        status_val = query.get("status", [""])[0]
        if status_val:
            if status_val not in ORDER_STATUS_FILTERS:
                raise HttpError(400, "invalid_filter", "Order status filter is invalid.")
            clauses.append("o.status = ?")
            values.append(status_val)
        pay_val = query.get("payment_status", [""])[0]
        if pay_val:
            if pay_val not in PAYMENT_STATUS_FILTERS:
                raise HttpError(400, "invalid_filter", "Payment status filter is invalid.")
            clauses.append("o.payment_status = ?")
            values.append(pay_val)
        start, end = Application._date_filter(query)
        if start:
            clauses.append("o.created_at >= ?")
            values.append(start)
        if end:
            clauses.append("o.created_at < ?")
            values.append(end)
        search = query.get("search", [""])[0].strip()[:120]
        if search:
            pattern = f"%{_escape_like(search)}%"
            clauses.append("(o.ticket LIKE ? ESCAPE '!' OR o.customer_name LIKE ? ESCAPE '!' "
                           "OR o.customer_phone LIKE ? ESCAPE '!' OR EXISTS "
                           "(SELECT 1 FROM documents d WHERE d.order_id = o.id AND d.shop_id = o.shop_id "
                           "AND d.original_name LIKE ? ESCAPE '!'))")
            values.extend([pattern] * 4)
        limit, offset = Application._page(query, 30, 100)
        base_where = " AND ".join(clauses)
        total = conn.execute(f"SELECT count(*) FROM orders o WHERE {base_where}", values).fetchone()[0]
        cursor = _decode_cursor(query.get("cursor", [""])[0], expected_len=2)
        page_clauses = list(clauses)
        page_values = list(values)
        if cursor is not None:
            page_clauses.append("(o.created_at < ? OR (o.created_at = ? AND o.id < ?))")
            page_values.extend([cursor[0], cursor[0], cursor[1]])
            offset = 0
        page_where = " AND ".join(page_clauses)
        offset_sql = "" if cursor is not None else " OFFSET ?"
        page_params = [*page_values, limit + 1] if cursor is not None else [*page_values, limit + 1, offset]
        rows = conn.execute(
            "WITH page_orders AS ("
            "  SELECT o.id, o.ticket, o.customer_name, o.customer_phone, o.status, o.payment_status, o.payment_method, "
            "  o.subtotal_paise, o.tax_paise, o.total_paise, o.created_at, o.updated_at "
            f"  FROM orders o WHERE {page_where} ORDER BY o.created_at DESC, o.id DESC LIMIT ?{offset_sql}"
            "), doc_stats AS ("
            "  SELECT d.order_id, count(*) AS document_count, coalesce(sum(d.page_count), 0) AS pages "
            "  FROM documents d WHERE d.shop_id = ? AND d.order_id IN (SELECT id FROM page_orders) GROUP BY d.order_id"
            "), claim_stats AS ("
            "  SELECT p.order_id, max(p.claimed_at) AS claimed_at, "
            "  max(CASE WHEN coalesce(p.customer_reference, '') != '' THEN p.customer_reference ELSE NULL END) AS customer_reference, "
            "  max(p.verification_note) AS verification_note "
            "  FROM payments p WHERE p.shop_id = ? "
            "  AND p.order_id IN (SELECT id FROM page_orders) AND p.status = 'pending' GROUP BY p.order_id"
            ") "
            "SELECT o.*, CASE WHEN c.claimed_at IS NOT NULL THEN 1 ELSE 0 END AS payment_claimed, "
            "c.claimed_at AS payment_claimed_at, c.customer_reference AS payment_reference, "
            "c.verification_note AS payment_verification_note, "
            "coalesce(ds.document_count, 0) AS document_count, coalesce(ds.pages, 0) AS pages "
            "FROM page_orders o LEFT JOIN doc_stats ds ON ds.order_id = o.id "
            "LEFT JOIN claim_stats c ON c.order_id = o.id ORDER BY o.created_at DESC, o.id DESC",
            [*page_params, shop_id, shop_id],
        ).fetchall()
        has_more = len(rows) > limit
        items = [dict(row) for row in rows[:limit]]
        next_cursor = _encode_cursor(items[-1]["created_at"], items[-1]["id"]) if has_more and items else None
        return {"orders": items, "total": total, "limit": limit, "offset": offset,
                "next_cursor": next_cursor, "has_more": has_more}

    @staticmethod
    def _order_details(conn, shop_id: str, order_id: str) -> dict:
        row = conn.execute("SELECT * FROM orders WHERE shop_id = ? AND id = ?", (shop_id, order_id)).fetchone()
        if not row:
            raise HttpError(404, "order_not_found", "Order not found.")
        order = dict(row)
        current_settings = shop_settings(conn, shop_id)
        shop = conn.execute("SELECT slug FROM shops WHERE id = ?", (shop_id,)).fetchone()
        order["automatic_printing_enabled"] = bool(current_settings["printing"].get("automatic_enabled"))
        order["available_payment_methods"] = {
            "counter": bool(current_settings["general"].get("cash_allowed")),
            "upi": bool(current_settings["general"].get("upi_id")),
            "razorpay": bool(shop and config.online_checkout_allowed(shop["slug"])),
        }
        order["pricing_snapshot"] = json.loads(order.pop("pricing_snapshot_json"))
        order["plan_usage"] = None if order["pricing_snapshot"].get("needs_review") else {
            "pages": count_pages(order["pricing_snapshot"])}
        order.pop("tracking_token_hash", None)
        order.pop("request_hash", None)
        order.pop("idempotency_key", None)
        order.pop("source_draft_id", None)
        raw_docs = [dict(document) for document in conn.execute(
            "SELECT * FROM documents WHERE shop_id = ? AND order_id = ? ORDER BY created_at, id",
            (shop_id, order_id))]
        available_names = None
        if config.DATABASE_URL and raw_docs:
            storage_names = [d["storage_name"] for d in raw_docs if d.get("storage_name") and not d["storage_name"].startswith("expired-")]
            available_names = set()
            if storage_names:
                placeholders = ",".join("?" * len(storage_names))
                for frow in conn.execute(f"SELECT name FROM document_files WHERE shop_id = ? AND name IN ({placeholders})",
                                          (shop_id, *storage_names)):
                    available_names.add(frow["name"])
        live_printers = collect_shop_live_printers(conn, shop_id, include_local=True)
        enabled_profiles = [
            {"id": p["id"], "name": p["name"], "display_name": p.get("display_name", p["name"]), "role": p.get("role", "both")}
            for p in (current_settings["printing"].get("printers") or []) if p.get("enabled", True)
        ]
        order["configured_printers"] = enabled_profiles
        seen_names = {p["name"].strip().lower() for p in enabled_profiles}
        extra_live = [
            {"id": "", "name": p["name"], "display_name": p["name"], "role": p.get("recommended_role") or ("color" if p.get("color") else "bw")}
            for p in live_printers if p["name"].strip().lower() not in seen_names
        ]
        order["available_printers"] = [*enabled_profiles, *extra_live]
        order["documents"] = []
        docs_by_id = {}
        for doc in raw_docs:
            doc["settings"] = json.loads(doc.pop("settings_json"))
            storage_name = doc.pop("storage_name", "")
            if available_names is not None:
                doc["file_available"] = bool(storage_name and not storage_name.startswith("expired-") and storage_name in available_names)
            else:
                try:
                    document_path(shop_id, storage_name)
                    doc["file_available"] = True
                except (OSError, ValueError):
                    doc["file_available"] = False
            rec_printer, rec_reason, rec_err = select_printer_for_job(
                current_settings, live_printers, doc["settings"], require_live=False,
            )
            doc["recommended_printer"] = rec_printer["name"] if rec_printer else None
            doc["routing_reason"] = rec_reason
            doc["routing_warning"] = rec_err
            docs_by_id[doc["id"]] = doc["settings"]
            order["documents"].append(doc)
        order["payments"] = [dict(item) for item in conn.execute(
            "SELECT id, provider, method, customer_reference, claimed_at, verified_by, verification_note, provider_order_id, provider_payment_id, amount_paise, status, created_at, updated_at, paid_at "
            "FROM payments WHERE shop_id = ? AND order_id = ? ORDER BY created_at DESC", (shop_id, order_id))]
        order["refunds"] = [dict(item) for item in conn.execute(
            "SELECT id, payment_id, amount_paise, provider_refund_id, status, reason, created_at, processed_at "
            "FROM refunds WHERE shop_id = ? AND payment_id IN (SELECT id FROM payments WHERE shop_id = ? AND order_id = ?) "
            "ORDER BY created_at DESC", (shop_id, shop_id, order_id))]
        raw_jobs = [dict(item) for item in conn.execute(
            "SELECT j.*, d.original_name FROM print_jobs j JOIN documents d ON d.id = j.document_id AND d.shop_id = j.shop_id "
            "WHERE j.shop_id = ? AND j.order_id = ? ORDER BY j.created_at", (shop_id, order_id))]
        for job in raw_jobs:
            if job.get("method") == "automatic" and not job.get("target_printer"):
                rec, reason, _ = select_printer_for_job(
                    current_settings, live_printers, docs_by_id.get(job["document_id"], {}), require_live=False,
                )
                job["predicted_printer"] = rec["name"] if rec else None
                job["routing_reason"] = job.get("routing_reason") or reason
            else:
                job["predicted_printer"] = job.get("target_printer")
        order["print_jobs"] = raw_jobs
        return order

    def _admin_routes(self, conn, segments, method, query, headers, body) -> Response:
        if not segments:
            raise HttpError(404, "not_found", "This dashboard route was not found.")
        if segments == ["payments"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "reports.view")
            limit, offset = self._page(query, 250)
            total = conn.execute("SELECT count(*) FROM payments WHERE shop_id = ?", (shop["id"],)).fetchone()[0]
            cursor = _decode_cursor(query.get("cursor", [""])[0], expected_len=2)
            clauses, params = ["p.shop_id = ?"], [shop["id"]]
            if cursor is not None:
                clauses.append("(p.created_at < ? OR (p.created_at = ? AND p.id < ?))")
                params.extend([cursor[0], cursor[0], cursor[1]])
                offset = 0
                sql = (
                    "SELECT p.id, p.order_id, o.ticket, o.customer_name, o.payment_method, o.status AS order_status, "
                    "p.provider, p.method, p.customer_reference, p.claimed_at, p.verified_by, p.verification_note, "
                    "p.provider_order_id, p.provider_payment_id, p.amount_paise, p.status, p.created_at, p.updated_at, p.paid_at "
                    "FROM payments p JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
                    f"WHERE {' AND '.join(clauses)} ORDER BY p.created_at DESC, p.id DESC LIMIT ?"
                )
                rows = conn.execute(sql, (*params, limit + 1)).fetchall()
            else:
                sql = (
                    "SELECT p.id, p.order_id, o.ticket, o.customer_name, o.payment_method, o.status AS order_status, "
                    "p.provider, p.method, p.customer_reference, p.claimed_at, p.verified_by, p.verification_note, "
                    "p.provider_order_id, p.provider_payment_id, p.amount_paise, p.status, p.created_at, p.updated_at, p.paid_at "
                    "FROM payments p JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
                    "WHERE p.shop_id = ? ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?"
                )
                rows = conn.execute(sql, (shop["id"], limit + 1, offset)).fetchall()
            has_more = len(rows) > limit
            payments = [dict(row) for row in rows[:limit]]
            next_cursor = _encode_cursor(payments[-1]["created_at"], payments[-1]["id"]) if has_more and payments else None
            pending_orders = [dict(row) for row in conn.execute(
                "SELECT o.id AS order_id, o.ticket, o.customer_name, o.customer_phone, o.payment_method, "
                "o.total_paise AS amount_paise, o.created_at, p.id AS payment_id, p.claimed_at, "
                "p.customer_reference, p.verification_note "
                "FROM orders o LEFT JOIN payments p ON p.order_id = o.id AND p.shop_id = o.shop_id "
                "AND p.provider = 'counter' AND p.status = 'pending' "
                "WHERE o.shop_id = ? AND o.status = 'awaiting_payment' AND o.payment_status = 'pending' "
                "ORDER BY CASE WHEN p.claimed_at IS NOT NULL THEN 0 WHEN o.payment_method = 'upi' THEN 1 ELSE 2 END, "
                "coalesce(p.claimed_at, o.created_at) ASC LIMIT 100",
                (shop["id"],),
            )]
            refunds = [dict(row) for row in conn.execute(
                "SELECT r.id, r.payment_id, r.amount_paise, r.provider_refund_id, r.status, r.reason, r.created_at, r.processed_at, "
                "p.order_id, o.ticket FROM refunds r JOIN payments p ON p.id = r.payment_id AND p.shop_id = r.shop_id "
                "JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id WHERE r.shop_id = ? "
                "ORDER BY r.created_at DESC LIMIT 250", (shop["id"],))]
            totals = self._payment_totals(conn, shop["id"])
            return json_response(200, {"payments": payments, "pending_orders": pending_orders,
                                       "refunds": refunds, "totals": totals,
                                       "total": total, "limit": limit, "offset": offset,
                                       "next_cursor": next_cursor, "has_more": has_more})
        if len(segments) == 3 and segments[0] == "orders" and segments[2] == "refunds" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "payments.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                if not conn.execute("SELECT 1 FROM orders WHERE shop_id = ? AND id = ?",
                                    (shop["id"], segments[1])).fetchone():
                    raise HttpError(404, "order_not_found", "Order not found.")
            try:
                refund = create_refund(conn, shop["id"], segments[1], payload.get("amount_paise"),
                                       payload.get("reason", ""), payload.get("idempotency_key", ""), user["id"])
            except PaymentGatewayError as error:
                raise HttpError(502, "refund_gateway_error", str(error)) from error
            return json_response(201, {"refund": refund})
        if len(segments) == 3 and segments[0] == "orders" and segments[2] == "review" and method == "POST":
            user, shop, settings = self._admin_context(conn, headers, "orders.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                result = finalize_page_count_review(conn, shop["id"], segments[1], payload.get("page_counts", {}),
                                                    payload.get("payment_method", ""), settings, user["id"])
            invalidate_shop(shop["id"])
            return json_response(200, {"order": result})
        if segments == ["dashboard"] and method == "GET":
            user, shop, member = self._shop_context(conn, headers, "orders.view")
            ver = CACHE.version(f"shop:{shop['id']}")
            dash_key = f"dashboard:{shop['id']}:v{ver}:{db_cache_stamp(conn)}"
            dashboard = CACHE.get_json(dash_key)
            if dashboard is None:
                dashboard = self._dashboard(conn, shop)
                CACHE.set_json(dash_key, dashboard, ttl_seconds=15)
            dashboard = dict(dashboard)
            dashboard["queue"] = shop_queue_snapshot(conn, shop["id"])
            if not has_permission(user, member, "reports.view"):
                for key in ("today_revenue_paise", "today_refunds_paise", "today_net_collected_paise",
                            "unknown_paid_time_paise", "unknown_refund_time_paise", "pending_amount_paise"):
                    dashboard.pop(key, None)
            if has_permission(user, member, "settings.manage") or has_permission(user, member, "printing.approve"):
                settings = shop_settings(conn, shop["id"])
                printers_list = [p for p in (settings["printing"].get("printers") or []) if p.get("enabled", True)]
                if has_permission(user, member, "printing.approve"):
                    bw_p = next((p.get("display_name") or p["name"] for p in printers_list if p.get("role") in ("bw", "both")),
                                settings["printing"].get("default_printer") or "")
                    color_p = next((p.get("display_name") or p["name"] for p in printers_list if p.get("role") in ("color", "both")),
                                   settings["printing"].get("color_printer") or "")
                    dashboard["printers_configured"] = len(printers_list)
                    dashboard["automatic_enabled"] = bool(settings["printing"].get("automatic_enabled"))
                    summary_parts = []
                    if bw_p:
                        summary_parts.append(f"B&W: {bw_p}")
                    if color_p:
                        summary_parts.append(f"Color: {color_p}")
                    dashboard["printer_summary"] = " · ".join(summary_parts) if summary_parts else ""
                if has_permission(user, member, "settings.manage"):
                    dashboard["plan_usage"] = shop_state(conn, shop["id"])
                    general_cfg = settings["general"]
                    dashboard["geofence"] = {
                        "enabled": bool(general_cfg.get("geofence_enabled", False)),
                        "radius_meters": int(general_cfg.get("geofence_radius_meters", 100)),
                        "configured": general_cfg.get("shop_latitude") is not None and general_cfg.get("shop_longitude") is not None,
                    }
                    dashboard["setup"] = {
                        "profile": bool(settings["profile"].get("address") and settings["profile"].get("phone")),
                        "prices": self._pricing_ready(settings),
                        "payments": bool(settings["general"].get("cash_allowed") or settings["general"].get("upi_id")
                                         or config.online_checkout_allowed(shop["slug"])),
                        "upi": bool(settings["general"].get("upi_id")),
                        "printers": bool(printers_list or settings["printing"].get("default_printer") or settings["printing"].get("color_printer")),
                        "printer_count": len(printers_list),
                        "automatic_enabled": bool(settings["printing"].get("automatic_enabled")),
                        "approved": bool(shop["approved_at"]),
                    }
            return json_response(200, {"dashboard": dashboard})
        if segments == ["billing"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "settings.manage")
            return json_response(200, owner_overview(conn, shop["id"]))
        if segments == ["billing", "request"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            request_plan(conn, shop["id"], self._json(body).get("plan_id"), user["id"])
            return json_response(200, owner_overview(conn, shop["id"]))
        if segments == ["orders"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "orders.view")
            return json_response(200, self._order_list(conn, shop["id"], query))
        if len(segments) == 2 and segments[0] == "orders" and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "orders.view")
            return json_response(200, {"order": self._order_details(conn, shop["id"], segments[1])})
        if (len(segments) == 5 and segments[0] == "orders" and segments[2] == "documents"
                and segments[4] in ("download", "original", "print") and method == "GET"):
            user, shop, _ = self._admin_context(conn, headers, "orders.download")
            doc = conn.execute("SELECT * FROM documents WHERE shop_id = ? AND order_id = ? AND id = ?",
                               (shop["id"], segments[1], segments[3])).fetchone()
            if not doc:
                raise HttpError(404, "document_not_found", "Document not found.")
            if doc["storage_name"].startswith("expired-"):
                raise HttpError(410, "document_expired", "The private document has expired and was removed by the shop's retention policy.")
            try:
                path = document_path(shop["id"], doc["storage_name"])
                content = path.read_bytes()
            except (OSError, ValueError) as error:
                raise HttpError(410, "document_unavailable", "This private document is no longer available.") from error
            if segments[4] == "print" and "pages_per_sheet" in json.loads(doc["settings_json"]):
                response = self._prepared_document(path, doc)
            else:
                response = self._document_response(content, doc)
            # Log successful document access without file names, data or tokens.
            from .accounts import log_action
            if headers.get("Range", "").startswith("bytes=") and not headers["Range"].startswith("bytes=0-"):
                return response  # Another piece of a download that is already logged.
            with atomic(conn):
                log_action(conn, shop["id"], user["id"], "document.accessed", "document", doc["id"],
                           {"representation": segments[4]})
            return response
        if len(segments) == 2 and segments[0] == "orders" and method == "PATCH":
            user, shop, _ = self._admin_context(conn, headers, "orders.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            return self._change_order_status(conn, shop, user, segments[1], payload.get("status", ""))
        if len(segments) == 3 and segments[0] == "orders" and segments[2] == "counter-payment" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "payments.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                result = mark_counter_paid(
                    conn, shop["id"], segments[1], user["id"],
                    payload.get("method"),
                    reference=payload.get("reference"),
                    accept_and_print=payload.get("accept_and_print") is True,
                )
            try:
                enqueue("prepare_order_pdfs", {"shop_id": shop["id"], "order_id": segments[1]},
                        shop_id=shop["id"], idempotency_key=f"prep:{segments[1]}")
            except Exception:
                pass
            # Return only operational fields; internal token digests and request IDs
            # are not part of a payment confirmation response.
            for key in ("tracking_token_hash", "request_hash", "idempotency_key", "source_draft_id"):
                result.pop(key, None)
            return json_response(200, {"order": result})
        if len(segments) == 3 and segments[0] == "orders" and segments[2] == "payment-reject" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "payments.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            result = reject_payment_claim(conn, shop["id"], segments[1], user["id"], payload.get("reason", ""))
            return json_response(200, {"order": result})
        if len(segments) == 3 and segments[0] == "orders" and segments[2] == "print-jobs" and method == "POST":
            user, shop, settings = self._admin_context(conn, headers, "printing.approve")
            self._csrf(user, headers)
            payload = self._json(body)
            overrides = payload.get("printer_overrides")
            if overrides is not None and (not isinstance(overrides, dict) or not all(
                isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in overrides.items()
            )):
                raise HttpError(400, "invalid_printer", "Printer overrides must map document IDs to printer names.")
            with atomic(conn):
                jobs = create_print_jobs(conn, shop["id"], segments[1], payload.get("method", ""), user["id"],
                                         settings, payload.get("confirm_risk") is True,
                                         payload.get("confirm_reprint") is True,
                                         retry_confirmed=payload.get("confirm_retry") is True,
                                         printer_overrides=overrides)
            invalidate_shop(shop["id"])
            return json_response(201, {"jobs": jobs})
        if segments == ["print-jobs"] and method == "GET":
            _, shop, settings = self._admin_context(conn, headers, "orders.view")
            try:
                limit = max(1, min(500, int(query.get("limit", ["200"])[0])))
                offset = max(0, min(2**63 - 1, int(query.get("offset", ["0"])[0])))
            except ValueError as exc:
                raise HttpError(400, "invalid_pagination", "Page size and offset must be whole numbers.") from exc
            rows = conn.execute(
                "SELECT j.*, o.ticket, o.payment_status, d.original_name, d.page_count, d.settings_json "
                "FROM print_jobs j JOIN orders o ON o.id = j.order_id AND o.shop_id = j.shop_id "
                "JOIN documents d ON d.id = j.document_id AND d.shop_id = j.shop_id "
                "WHERE j.shop_id = ? ORDER BY CASE j.status WHEN 'queued' THEN 0 WHEN 'failed' THEN 1 ELSE 2 END, "
                "j.priority DESC, j.created_at LIMIT ? OFFSET ?",
                (shop["id"], limit + 1, offset),
            ).fetchall()
            has_more = len(rows) > limit
            live_printers = collect_shop_live_printers(conn, shop["id"], include_local=True)
            jobs = []
            for row in rows[:limit]:
                item = dict(row)
                item["settings"] = json.loads(item["settings_json"])
                if item.get("method") == "automatic":
                    if item.get("target_printer"):
                        item["effective_printer"] = item["target_printer"]
                    else:
                        rec, reason, _ = select_printer_for_job(settings, live_printers, item["settings"], require_live=False)
                        item["effective_printer"] = rec["name"] if rec else None
                        item["routing_reason"] = item.get("routing_reason") or reason
                else:
                    item["effective_printer"] = None
                jobs.append(item)
            return json_response(200, {"jobs": jobs, "limit": limit, "offset": offset, "has_more": has_more})
        if len(segments) == 3 and segments[0] == "print-jobs" and segments[2] in ("confirm", "state") and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "printing.approve")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                if segments[2] == "confirm":
                    job = owner_confirm_printed(conn, shop["id"], segments[1], user["id"],
                                                binding_confirmed=payload.get("binding_confirmed") is True)
                else:
                    job = manual_job_state(conn, shop["id"], segments[1], payload.get("status", ""),
                                           user["id"], payload.get("detail", ""),
                                           binding_confirmed=payload.get("binding_confirmed") is True)
            invalidate_shop(shop["id"])
            return json_response(200, {"job": job})
        if len(segments) == 3 and segments[0] == "print-jobs" and segments[2] == "resolve" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "printing.approve")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                job = resolve_unknown_submission(conn, shop["id"], segments[1], payload.get("result", ""), user["id"],
                                                 binding_confirmed=payload.get("binding_confirmed") is True)
            invalidate_shop(shop["id"])
            return json_response(200, {"job": job})
        if len(segments) == 3 and segments[0] == "print-jobs" and segments[2] == "queue" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "printing.approve")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                job = update_queue_job(conn, shop["id"], segments[1], payload.get("action", ""),
                                       user["id"], payload.get("priority"))
            invalidate_shop(shop["id"])
            return json_response(200, {"job": job})
        if len(segments) == 3 and segments[0] == "print-jobs" and segments[2] == "printer" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "printing.approve")
            self._csrf(user, headers)
            payload = self._json(body)
            printer = payload.get("printer")
            if printer is not None and not isinstance(printer, str):
                raise HttpError(400, "invalid_printer", "Printer name must be text or empty for automatic routing.")
            with atomic(conn):
                job = set_job_printer(conn, shop["id"], segments[1], printer, user["id"])
            invalidate_shop(shop["id"])
            return json_response(200, {"job": job})
        if segments == ["printers"] and method == "GET":
            _, shop, settings = self._admin_context(conn, headers, "orders.view")
            return json_response(200, list_shop_printers(conn, shop["id"], settings))
        if segments == ["printers", "detect"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            with atomic(conn):
                result = detect_shop_printers(conn, shop["id"], user["id"])
            return json_response(200, result)
        if segments == ["printers", "auto-configure"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            payload = self._json(body) if body else {}
            with atomic(conn):
                result = auto_configure_printers(conn, shop["id"], user["id"], payload)
            return json_response(200, result)
        if segments == ["printers"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                printer = add_shop_printer(conn, shop["id"], user["id"], payload)
            return json_response(201, {"printer": printer})
        if len(segments) == 2 and segments[0] == "printers" and method == "PATCH":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            with atomic(conn):
                printer = update_shop_printer(conn, shop["id"], user["id"], segments[1], payload)
            return json_response(200, {"printer": printer})
        if len(segments) == 2 and segments[0] == "printers" and method == "DELETE":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            with atomic(conn):
                removed = delete_shop_printer(conn, shop["id"], user["id"], segments[1])
            return json_response(200, {"deleted": True, "printer": removed})
        if segments == ["agents"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "printing.approve")
            with atomic(conn):
                conn.execute("UPDATE print_agents SET status = 'offline' WHERE shop_id = ? AND revoked_at IS NULL "
                             "AND last_heartbeat_at < ?", (shop["id"], self._minutes_ago(1)))
            return json_response(200, {"agents": list_agents(conn, shop["id"])})
        if segments == ["agents", "pairing-code"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            with atomic(conn):
                code, expires = create_pairing_code(conn, shop["id"], user["id"])
            return json_response(201, {"pairing_code": code, "expires_at": expires,
                                       "agent_command": "python3 print_agent/agent.py"})
        if len(segments) == 2 and segments[0] == "agents" and method == "DELETE":
            user, shop, _ = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            with atomic(conn):
                updated = conn.execute("UPDATE print_agents SET revoked_at = ?, status = 'revoked', token_hash = ? "
                                       "WHERE shop_id = ? AND id = ? AND revoked_at IS NULL",
                                       (now_iso(), f"revoked:{uuid.uuid4()}", shop["id"], segments[1])).rowcount
                if not updated:
                    raise HttpError(404, "agent_not_found", "Print Agent not found.")
                conn.execute("UPDATE print_jobs SET status = 'failed', error_message = 'Print Agent was revoked.', updated_at = ? "
                             "WHERE shop_id = ? AND agent_id = ? AND status IN ('claimed','downloading')",
                             (now_iso(), shop["id"], segments[1]))
            invalidate_shop(shop["id"])
            return json_response(200, {"revoked": True})
        if segments == ["settings"] and method == "GET":
            user, shop, member = self._shop_context(conn, headers)
            settings = shop_settings(conn, shop["id"])
            if not has_permission(user, member, "settings.manage"):
                if not has_permission(user, member, "prices.manage"):
                    raise HttpError(403, "permission_denied", "You do not have permission for this action.")
                return json_response(200, {"settings": {
                    "pricing": settings["pricing"],
                    "general": {k: settings["general"][k] for k in ("enabled_paper_sizes", "enabled_add_ons")},
                }, "shop": {"slug": shop["slug"], "name": shop["name"], "status": shop["status"]}})
            is_owner = bool(member and member["role"] == "owner")
            general_view = dict(settings["general"])
            webhook_configured = bool(general_view.get("upi_webhook_secret"))
            if not is_owner:
                general_view["upi_webhook_secret"] = ""
            if config.is_public():
                general_view["formats"] = [item for item in general_view["formats"]
                                           if item in ("pdf", "jpg", "jpeg", "png")]
            return json_response(200, {"settings": {**settings, "general": general_view, "profile": {**settings["profile"], "name": shop["name"]}},
                                       "shop": {"slug": shop["slug"], "status": shop["status"], "is_owner": is_owner},
                                       "payments": {"razorpay_configured": config.online_checkout_allowed(shop["slug"]),
                                                    "webhook_configured": config.online_checkout_allowed(shop["slug"]) and bool(config.RAZORPAY_WEBHOOK_SECRET),
                                                    "upi_webhook_configured": webhook_configured}})
        if segments == ["settings"] and method == "PUT":
            user, shop, settings = self._admin_context(conn, headers)
            payload = self._json(body)
            key, value = payload.get("key", ""), payload.get("value", {})
            required = {"profile": "settings.manage", "pricing": "prices.manage", "general": "settings.manage", "printing": "settings.manage"}
            if not isinstance(key, str) or key not in required:
                raise HttpError(400, "invalid_setting", "Choose a supported shop setting.")
            self._admin_context(conn, headers, required[key])
            self._csrf(user, headers)
            cleaned = self._validate_setting(key, value, settings)
            old_upi = settings["general"].get("upi_id", "")
            new_upi = cleaned.get("upi_id", "") if key == "general" else None
            old_secret = settings["general"].get("upi_webhook_secret", "")
            new_secret = cleaned.get("upi_webhook_secret", "") if key == "general" else None
            upi_changed = new_upi is not None and new_upi != old_upi
            secret_changed = new_secret is not None and new_secret != old_secret
            if upi_changed or secret_changed:
                # Customers' money follows this ID and webhook secret, so staff and support cannot alter them.
                member = membership(conn, user["id"], shop["id"])
                if not member or member["role"] != "owner":
                    raise HttpError(403, "owner_only", "Only the shop owner can change the UPI ID or webhook secret.")
            with atomic(conn):
                from .accounts import log_action
                if upi_changed:
                    log_action(conn, shop["id"], user["id"], "settings.upi_id_changed", "shop_setting", "upi_id", {"from": old_upi, "to": new_upi})
                if secret_changed:
                    log_action(conn, shop["id"], user["id"], "settings.upi_webhook_changed", "shop_setting", "upi_webhook_secret", {"configured": bool(new_secret)})
                save_setting(conn, shop["id"], key, cleaned, user["id"], tuple(DEFAULT_SETTINGS))
                if key == "profile":
                    conn.execute("UPDATE shops SET name = ? WHERE id = ?", (cleaned.get("name", shop["name"]), shop["id"]))
                    cleaned = {k: v for k, v in cleaned.items() if k != "name"}
                    conn.execute("UPDATE shop_settings SET value_json = ? WHERE shop_id = ? AND setting_key = 'profile'",
                                 (json.dumps(cleaned, separators=(",", ":")), shop["id"]))
                    invalidate_platform()
            invalidate_shop(shop["id"], shop["slug"])
            return json_response(200, {"saved": key})
        if segments == ["geofence"] and method == "POST":
            user, shop, settings = self._admin_context(conn, headers, "settings.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            patch = {}
            if "enabled" in payload:
                patch["geofence_enabled"] = payload["enabled"]
            if "radius_meters" in payload and payload["radius_meters"] is not None:
                patch["geofence_radius_meters"] = payload["radius_meters"]
            if "latitude" in payload:
                patch["shop_latitude"] = payload["latitude"]
            if "longitude" in payload:
                patch["shop_longitude"] = payload["longitude"]
            cleaned = self._validate_setting("general", patch, settings)
            with atomic(conn):
                from .accounts import log_action
                save_setting(conn, shop["id"], "general", cleaned, user["id"], tuple(DEFAULT_SETTINGS))
                log_action(
                    conn, shop["id"], user["id"], "settings.geofence_toggled", "shop_setting", "geofence",
                    {"enabled": cleaned["geofence_enabled"], "radius_meters": cleaned["geofence_radius_meters"]},
                )
            invalidate_shop(shop["id"], shop["slug"])
            return json_response(200, {
                "geofence": {
                    "enabled": bool(cleaned["geofence_enabled"]),
                    "radius_meters": int(cleaned["geofence_radius_meters"]),
                    "configured": cleaned["shop_latitude"] is not None and cleaned["shop_longitude"] is not None,
                    "shop_latitude": cleaned["shop_latitude"],
                    "shop_longitude": cleaned["shop_longitude"],
                }
            })
        if segments == ["qr.svg"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "settings.manage")
            qr = make_qr_svg(f"{config.PUBLIC_BASE_URL}/?shop={shop['slug']}")
            return Response(200, qr.encode(), "image/svg+xml; charset=utf-8", {"Content-Disposition": "attachment; filename=shop-qr.svg", "Cache-Control": "private, no-store"})
        if segments == ["reports.csv"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "reports.view")
            return self._report_csv(conn, shop["id"], query)
        if segments == ["payments.csv"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "reports.view")
            return self._payment_report_csv(conn, shop["id"])
        if segments == ["notifications", "read-all"] and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "orders.view")
            self._csrf(user, headers)
            with atomic(conn):
                conn.execute("UPDATE notifications SET read_at = ? WHERE shop_id = ? AND audience = 'owner' AND read_at IS NULL",
                             (now_iso(), shop["id"]))
            return json_response(200, {"read": True})
        if segments == ["notifications"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "orders.view")
            try:
                limit = max(1, min(200, int(query.get("limit", ["50"])[0])))
            except ValueError as exc:
                raise HttpError(400, "invalid_pagination", "Page size must be a whole number.") from exc
            cursor = _decode_cursor(query.get("cursor", [""])[0], expected_len=2)
            clauses, params = ["shop_id = ?", "audience = 'owner'"], [shop["id"]]
            if cursor is not None:
                clauses.append("(created_at < ? OR (created_at = ? AND id < ?))")
                params.extend([cursor[0], cursor[0], cursor[1]])
            rows = conn.execute(
                f"SELECT * FROM notifications WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            items = [dict(row) for row in rows[:limit]]
            next_cursor = _encode_cursor(items[-1]["created_at"], items[-1]["id"]) if has_more and items else None
            return json_response(200, {"notifications": items, "next_cursor": next_cursor, "has_more": has_more})
        if len(segments) == 3 and segments[0] == "notifications" and segments[2] == "read" and method == "POST":
            user, shop, _ = self._admin_context(conn, headers, "orders.view")
            self._csrf(user, headers)
            with atomic(conn):
                conn.execute("UPDATE notifications SET read_at = ? WHERE shop_id = ? AND id = ? AND audience = 'owner'",
                             (now_iso(), shop["id"], segments[1]))
            return json_response(200, {"read": True})
        if segments == ["staff"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "staff.manage")
            rows = conn.execute("SELECT u.id, u.email, u.name, u.disabled, m.role, m.is_active, m.permissions_json, m.created_at "
                                "FROM shop_members m JOIN users u ON u.id = m.user_id WHERE m.shop_id = ? AND m.role = 'staff' "
                                "ORDER BY u.name", (shop["id"],)).fetchall()
            return json_response(200, {"staff": [{**dict(row), "permissions": json.loads(row["permissions_json"])} for row in rows]})
        if segments == ["audit"] and method == "GET":
            _, shop, _ = self._admin_context(conn, headers, "staff.manage")
            try:
                limit = max(1, min(200, int(query.get("limit", ["100"])[0])))
            except ValueError as exc:
                raise HttpError(400, "invalid_pagination", "Page size must be a whole number.") from exc
            cursor = _decode_cursor(query.get("cursor", [""])[0], expected_len=2)
            clauses, params = ["a.shop_id = ?"], [shop["id"]]
            if cursor is not None:
                clauses.append("(a.created_at < ? OR (a.created_at = ? AND a.id < ?))")
                params.extend([cursor[0], cursor[0], cursor[1]])
            rows = conn.execute(
                "SELECT a.id, a.action, a.entity_type, a.entity_id, a.details_json, a.created_at, u.name AS actor_name "
                f"FROM audit_log a LEFT JOIN users u ON u.id = a.actor_id WHERE {' AND '.join(clauses)} "
                "ORDER BY a.created_at DESC, a.id DESC LIMIT ?", (*params, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            entries = []
            for row in rows[:limit]:
                entry = dict(row)
                try:
                    entry["details"] = json.loads(entry.pop("details_json") or "{}")
                except (TypeError, json.JSONDecodeError):
                    entry["details"] = {}
                    entry.pop("details_json", None)
                entries.append(entry)
            next_cursor = _encode_cursor(entries[-1]["created_at"], entries[-1]["id"]) if has_more and entries else None
            return json_response(200, {"activity": entries, "next_cursor": next_cursor, "has_more": has_more})
        if segments == ["staff"] and method == "POST":
            user, shop, actor_member = self._shop_context(conn, headers, "staff.manage")
            self._csrf(user, headers)
            payload = self._json(body)
            name, email, password = payload.get("name", ""), payload.get("email", ""), payload.get("password", "")
            permissions = self._clean_permissions(payload.get("permissions", {}))
            if not isinstance(name, str) or not name.strip() or len(name) > 120 or not isinstance(email, str) or not isinstance(password, str):
                raise HttpError(400, "invalid_staff", "Staff name, email, and password are required.")
            clean_email = normalized_email(email)
            self._check_grant_scope(user, actor_member, permissions)
            member_id = str(uuid.uuid4())
            if not self.auth_slots.acquire(blocking=False):
                raise HttpError(429, "account_busy", "Account service is temporarily busy.", {"Retry-After": "3"})
            try:
                verifier = password_hash(password)
            finally:
                self.auth_slots.release()
            with atomic(conn):
                user, shop, actor_member = self._shop_context(conn, headers, "staff.manage")
                self._csrf(user, headers)
                self._check_grant_scope(user, actor_member, permissions)
                conn.execute("INSERT INTO users(id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                             (member_id, clean_email, name.strip(), verifier, now_iso()))
                conn.execute("INSERT INTO shop_members(shop_id, user_id, role, permissions_json, created_at) VALUES (?, ?, 'staff', ?, ?)",
                             (shop["id"], member_id, json.dumps(permissions), now_iso()))
                from .accounts import log_action
                log_action(conn, shop["id"], user["id"], "staff.created", "user", member_id)
            return json_response(201, {"staff": {"id": member_id, "email": clean_email, "name": name.strip(), "permissions": permissions}})
        if len(segments) == 3 and segments[0] == "staff" and segments[2] == "reset-link" and method == "POST":
            user, shop, actor_member = self._shop_context(conn, headers, "staff.manage")
            self._csrf(user, headers)
            target = conn.execute("SELECT permissions_json FROM shop_members WHERE shop_id = ? AND user_id = ? AND role = 'staff'",
                                  (shop["id"], segments[1])).fetchone()
            if not target or segments[1] == user["id"]:
                raise HttpError(404, "staff_not_found", "Staff member not found.")
            self._check_grant_scope(user, actor_member, json.loads(target["permissions_json"] or "{}"))
            return self._reset_link(conn, segments[1], user["id"], shop["id"])
        if len(segments) == 2 and segments[0] == "staff" and method == "PATCH":
            user, shop, actor_member = self._shop_context(conn, headers, "staff.manage")
            self._csrf(user, headers)
            if segments[1] == user["id"]:
                raise HttpError(403, "self_permission_change", "Ask another authorized manager to change your own staff access.")
            payload = self._json(body)
            permissions = self._clean_permissions(payload["permissions"]) if "permissions" in payload else None
            enabled = payload.get("enabled")
            if enabled is not None and not isinstance(enabled, bool):
                raise HttpError(400, "invalid_staff", "Enabled must be true or false.")
            with atomic(conn):
                user, shop, actor_member = self._shop_context(conn, headers, "staff.manage")
                self._csrf(user, headers)
                member = conn.execute("SELECT u.id, m.permissions_json FROM shop_members m JOIN users u ON u.id = m.user_id "
                                      "WHERE m.shop_id = ? AND m.user_id = ? AND m.role = 'staff'",
                                      (shop["id"], segments[1])).fetchone()
                if not member:
                    raise HttpError(404, "staff_not_found", "Staff member not found.")
                # A delegated manager may neither grant privileges they do not hold
                # nor disable/rewrite a more privileged staff account.
                self._check_grant_scope(user, actor_member, json.loads(member["permissions_json"] or "{}"))
                if permissions is not None:
                    self._check_grant_scope(user, actor_member, permissions)
                    conn.execute("UPDATE shop_members SET permissions_json = ? WHERE shop_id = ? AND user_id = ?",
                                 (json.dumps(permissions), shop["id"], segments[1]))
                if enabled is not None:
                    conn.execute("UPDATE shop_members SET is_active = ? WHERE shop_id = ? AND user_id = ?",
                                 (int(enabled), shop["id"], segments[1]))
                    if not enabled and not conn.execute(
                        "SELECT 1 FROM shop_members WHERE user_id = ? AND is_active = 1", (segments[1],)
                    ).fetchone():
                        conn.execute("DELETE FROM sessions WHERE user_id = ?", (segments[1],))
                from .accounts import log_action
                log_action(conn, shop["id"], user["id"], "staff.updated", "user", segments[1])
            return json_response(200, {"updated": True})
        raise HttpError(404, "not_found", "This dashboard route was not found.")

    @staticmethod
    def _reset_link(conn, user_id: str, actor_id: str, shop_id: str) -> Response:
        token, expires = create_reset_link(conn, user_id, actor_id, shop_id)
        # After the #, so the secret never reaches a server log.
        return json_response(201, {"url": f"{config.PUBLIC_BASE_URL}/reset#{token}", "expires_at": expires})

    @staticmethod
    def _clean_permissions(value: dict) -> dict:
        if not isinstance(value, dict) or set(value) - set(PERMISSION_NAMES):
            raise HttpError(400, "invalid_permissions", "Choose valid staff permissions.")
        if any(not isinstance(item, bool) for item in value.values()):
            raise HttpError(400, "invalid_permissions", "Staff permissions must be true or false.")
        return {key: value.get(key, False) for key in PERMISSION_NAMES}

    @staticmethod
    def _check_grant_scope(user: dict, actor_member: dict, requested: dict) -> None:
        if actor_member.get("role") == "owner" or user.get("global_role") == "super_admin":
            return
        if not isinstance(requested, dict) or any(
            value is True and not has_permission(user, actor_member, permission)
            for permission, value in requested.items()
        ):
            raise HttpError(403, "permission_delegation_denied", "You can only manage staff within your own permission scope.")

    @staticmethod
    def _parse_coord(raw, label: str, low: float, high: float) -> float | None:
        if raw is None or raw == "":
            return None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise HttpError(400, "invalid_general", f"{label} must be a valid number.")
        val = float(raw)
        if not math.isfinite(val) or not (low <= val <= high):
            raise HttpError(400, "invalid_general", f"{label} must be between {int(low)} and {int(high)}.")
        return round(val, 6)

    @staticmethod
    def _haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
        r = 6_371_000.0
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return 2 * r * math.asin(min(1.0, math.sqrt(max(0.0, a))))

    @classmethod
    def _check_customer_geofence(cls, general: dict, shop_name: str, customer_loc) -> tuple[bool, int | None, int]:
        radius = int(general.get("geofence_radius_meters", 100))
        shop_lat = general.get("shop_latitude")
        shop_lng = general.get("shop_longitude")
        if not general.get("geofence_enabled") or shop_lat is None or shop_lng is None:
            return True, None, radius
        if not isinstance(customer_loc, dict):
            raise HttpError(
                403,
                "location_required",
                f"{shop_name} is currently accepting orders only within {radius}m of the shop counter. Allow location access and retry.",
            )
        raw_lat, raw_lng = customer_loc.get("lat"), customer_loc.get("lng")
        if (isinstance(raw_lat, bool) or isinstance(raw_lng, bool)
                or not isinstance(raw_lat, (int, float)) or not isinstance(raw_lng, (int, float))):
            raise HttpError(403, "location_required", "Valid GPS coordinates are required to send a request at this shop.")
        clat, clng = float(raw_lat), float(raw_lng)
        if not math.isfinite(clat) or not math.isfinite(clng) or not (-90.0 <= clat <= 90.0) or not (-180.0 <= clng <= 180.0):
            raise HttpError(400, "invalid_location", "Location coordinates are out of range.")
        dist_m = round(cls._haversine_meters(float(shop_lat), float(shop_lng), clat, clng))
        return dist_m <= radius, dist_m, radius

    @staticmethod
    def _validate_setting(key: str, incoming: dict, current: dict) -> dict:
        if not isinstance(incoming, dict):
            raise HttpError(400, "invalid_setting", "Setting value must be an object.")
        value = {**current[key], **incoming}
        if key == "profile":
            allowed = {"name", "address", "phone", "email", "instructions", "availability", "service_available", "estimated_minutes"}
            if set(incoming) - allowed:
                raise HttpError(400, "invalid_profile", "Shop profile contains unsupported fields.")
            if "name" in incoming and (not isinstance(value["name"], str) or not value["name"].strip() or len(value["name"]) > 120):
                raise HttpError(400, "invalid_profile", "Shop name must contain 1 to 120 characters.")
            if not isinstance(value.get("service_available"), bool) or value.get("availability") not in ("open", "busy", "closed"):
                raise HttpError(400, "invalid_profile", "Shop availability settings are invalid.")
            for field_name in ("address", "phone", "email", "instructions"):
                if not isinstance(value.get(field_name, ""), str) or len(value[field_name]) > 500:
                    raise HttpError(400, "invalid_profile", f"{field_name.title()} is too long.")
            estimated = value.get("estimated_minutes")
            if estimated is not None and (type(estimated) is not int or not 1 <= estimated <= 10080):
                raise HttpError(400, "invalid_profile", "Estimated processing time must be a whole number of 1 to 10080 minutes.")
            return value
        if key == "pricing":
            allowed = {"rates", "minimum_order_paise", "service_fee_paise", "tax_rate_bps", "discount_rate_bps", "binding_per_copy_paise", "stapling_per_copy_paise"}
            if set(incoming) - allowed or not isinstance(value.get("rates"), dict):
                raise HttpError(400, "invalid_pricing", "Pricing settings are invalid.")
            for paper, rates in value["rates"].items():
                if paper not in ("A4", "A3", "LEGAL", "LETTER") or not isinstance(rates, dict):
                    raise HttpError(400, "invalid_pricing", "Choose a supported paper size and price table.")
                for rate_name, amount in rates.items():
                    if rate_name not in ("bw_simplex_per_side", "bw_duplex_per_sheet", "color_simplex_per_side", "color_duplex_per_sheet"):
                        raise HttpError(400, "invalid_pricing", "A price table contains an unsupported unit.")
                    if isinstance(amount, bool) or not isinstance(amount, int) or not 0 <= amount <= 100_000_000:
                        raise HttpError(400, "invalid_pricing", "Prices must be entered as whole paise amounts.")
            for field_name in ("minimum_order_paise", "service_fee_paise", "binding_per_copy_paise", "stapling_per_copy_paise"):
                amount = value.get(field_name, 0)
                if isinstance(amount, bool) or not isinstance(amount, int) or not 0 <= amount <= 100_000_000:
                    raise HttpError(400, "invalid_pricing", f"{field_name.replace('_', ' ').title()} must be whole paise.")
            tax = value.get("tax_rate_bps", 0)
            if isinstance(tax, bool) or not isinstance(tax, int) or not 0 <= tax <= 10000:
                raise HttpError(400, "invalid_pricing", "Tax must be between 0 and 100 percent.")
            discount = value.get("discount_rate_bps", 0)
            if isinstance(discount, bool) or not isinstance(discount, int) or not 0 <= discount <= 10000:
                raise HttpError(400, "invalid_pricing", "Discount must be between 0 and 100 percent.")
            return value
        if key == "general":
            allowed = set(DEFAULT_SETTINGS["general"])
            if set(incoming) - allowed:
                raise HttpError(400, "invalid_general", "General settings contain unsupported fields.")
            for setting, low, high in (("max_file_bytes", 1024, 30 * 1024 * 1024), ("max_files", 1, 30),
                                       ("max_pages", 1, 5000), ("retention_days", 1, 90)):
                item = value.get(setting)
                if isinstance(item, bool) or not isinstance(item, int) or not low <= item <= high:
                    raise HttpError(400, "invalid_general", f"{setting.replace('_', ' ').title()} is outside the allowed range.")
            if not isinstance(value.get("cash_allowed"), bool):
                raise HttpError(400, "invalid_general", "Counter payment must be enabled or disabled.")
            if not isinstance(value.get("require_upi_reference"), bool):
                raise HttpError(400, "invalid_general", "Require UPI reference must be enabled or disabled.")
            if not isinstance(value.get("geofence_enabled"), bool):
                raise HttpError(400, "invalid_general", "Counter radius mode must be enabled or disabled.")
            radius = value.get("geofence_radius_meters", 100)
            if isinstance(radius, bool) or not isinstance(radius, int) or not 25 <= radius <= 5000:
                raise HttpError(400, "invalid_general", "Shop radius must be between 25 and 5000 meters.")
            value["geofence_radius_meters"] = radius
            value["shop_latitude"] = Application._parse_coord(value.get("shop_latitude"), "Shop latitude", -90.0, 90.0)
            value["shop_longitude"] = Application._parse_coord(value.get("shop_longitude"), "Shop longitude", -180.0, 180.0)
            if (value["shop_latitude"] is None) != (value["shop_longitude"] is None):
                raise HttpError(400, "invalid_general", "Enter both shop latitude and longitude, or leave both blank.")
            if value["geofence_enabled"] and value["shop_latitude"] is None:
                raise HttpError(422, "location_required", "Set your shop latitude and longitude before limiting orders by counter radius.")
            value["upi_id"] = clean_upi_id(value.get("upi_id", ""))
            webhook_secret = value.get("upi_webhook_secret", "")
            if not isinstance(webhook_secret, str):
                raise HttpError(400, "invalid_general", "UPI webhook secret must be text.")
            webhook_secret = webhook_secret.strip()
            if webhook_secret and (len(webhook_secret) < 16 or len(webhook_secret) > 128 or any(ord(ch) < 33 for ch in webhook_secret)):
                raise HttpError(400, "invalid_general", "UPI webhook secret must be empty or 16-128 non-space characters.")
            value["upi_webhook_secret"] = webhook_secret
            if value.get("currency") != "INR" or value.get("timezone") != "Asia/Kolkata":
                raise HttpError(400, "invalid_general", "V1 supports INR and Asia/Kolkata time only.")
            formats = value.get("formats")
            allowed_formats = {"pdf", "jpg", "jpeg", "png", "doc", "docx"}
            if (not isinstance(formats, list) or not formats or not all(isinstance(item, str) for item in formats)
                    or set(formats) - allowed_formats):
                raise HttpError(400, "invalid_general", "Choose supported upload formats.")
            if set(formats) & {"doc", "docx"}:
                if config.is_public():
                    if "formats" in incoming:
                        raise HttpError(422, "conversion_unavailable", "Word uploads are disabled in production until isolated conversion is available.")
                    formats = [item for item in formats if item not in ("doc", "docx")]
                    value["formats"] = formats or ["pdf"]
            if set(formats) & {"doc", "docx"}:
                import shutil
                if not (shutil.which("libreoffice") or shutil.which("soffice")):
                    raise HttpError(422, "conversion_unavailable", "Install LibreOffice before enabling Word document uploads.")
            paper = value.get("enabled_paper_sizes")
            if (not isinstance(paper, list) or not paper or not all(isinstance(item, str) for item in paper)
                    or set(paper) - {"A4", "A3", "LEGAL", "LETTER"}):
                raise HttpError(400, "invalid_general", "Choose supported paper sizes.")
            addons = value.get("enabled_add_ons")
            if not isinstance(addons, list) or not all(isinstance(item, str) for item in addons) or set(addons) - {"binding", "stapling"}:
                raise HttpError(400, "invalid_general", "Choose supported additional services.")
            return value
        if key == "printing":
            allowed = set(DEFAULT_SETTINGS["printing"])
            if set(incoming) - allowed or value.get("mode") not in ("manual", "automatic"):
                raise HttpError(400, "invalid_printing", "Printing settings are invalid.")
            for flag in ("automatic_enabled", "manual_approval", "approve_color", "approve_large_jobs",
                         "auto_select_by_driver", "auto_retry_on_error",
                         "fallback_to_color_on_bw_outage", "auto_complete_unattended"):
                if not isinstance(value.get(flag), bool):
                    raise HttpError(400, "invalid_printing", f"{flag.replace('_', ' ').title()} must be true or false.")
            for setting, low, high in (("large_job_pages", 1, 5000), ("max_pages_per_job", 1, 5000),
                                       ("max_copies", 1, 99), ("retry_limit", 0, 5)):
                item = value.get(setting)
                if isinstance(item, bool) or not isinstance(item, int) or not low <= item <= high:
                    raise HttpError(400, "invalid_printing", f"{setting.replace('_', ' ').title()} is outside the allowed range.")
            for printer in ("default_printer", "color_printer"):
                if not isinstance(value.get(printer), str) or len(value[printer]) > 160:
                    raise HttpError(400, "invalid_printing", "Printer names must be 160 characters or fewer.")
            if "printers" in incoming:
                value["printers"] = normalize_printer_profiles(incoming["printers"])
                value = sync_legacy_printer_fields(value)
            else:
                value["printers"] = normalize_printer_profiles(value.get("printers") or [])
            return value
        raise HttpError(400, "invalid_setting", "Setting value is invalid.")

    def _change_order_status(self, conn, shop: dict, user: dict, order_id: str, status: str) -> Response:
        if not isinstance(status, str):
            raise HttpError(400, "invalid_status", "Choose a valid order status.")
        transitions = {
            "payment_verification": {"cancelled"}, "awaiting_payment": {"cancelled"}, "confirmed": {"queued", "cancelled", "failed"},
            "queued": {"preparing_documents", "ready_for_printing", "printing", "cancelled", "failed"},
            "preparing_documents": {"ready_for_printing", "cancelled", "failed"},
            "ready_for_printing": {"printing", "cancelled", "failed"},
            "printing": {"partially_completed", "ready_for_collection", "completed", "failed"},
            "partially_completed": {"ready_for_collection", "completed", "failed"},
            "ready_for_collection": {"completed"}, "failed": {"queued", "cancelled"},
        }
        with atomic(conn):
            order = conn.execute("SELECT * FROM orders WHERE shop_id = ? AND id = ?", (shop["id"], order_id)).fetchone()
            if not order:
                raise HttpError(404, "order_not_found", "Order not found.")
            if status not in transitions.get(order["status"], set()):
                raise HttpError(409, "invalid_transition", f"Order cannot move from {order['status']} to {status}.")
            if status in ("queued", "preparing_documents", "ready_for_printing", "printing", "partially_completed", "ready_for_collection", "completed") and order["payment_status"] != "paid":
                raise HttpError(409, "payment_required", "Verify payment before moving an order into production.")
            if status in ("ready_for_collection", "completed"):
                # At least one successfully completed job for every document.
                # Historical failed/cancelled attempts do not block a later success,
                # but in-progress/uncertain current jobs must still be resolved.
                docs = conn.execute("SELECT count(*) FROM documents WHERE shop_id = ? AND order_id = ?",
                                    (shop["id"], order_id)).fetchone()[0]
                missing = conn.execute(
                    "SELECT count(*) FROM documents d WHERE d.shop_id = ? AND d.order_id = ? AND NOT EXISTS "
                    "(SELECT 1 FROM print_jobs j WHERE j.shop_id = d.shop_id AND j.order_id = d.order_id "
                    "AND j.document_id = d.id AND j.status = 'completed')", (shop["id"], order_id)
                ).fetchone()[0]
                unfinished = conn.execute(
                    "SELECT count(*) FROM print_jobs WHERE shop_id = ? AND order_id = ? "
                    "AND status NOT IN ('completed','failed','cancelled')", (shop["id"], order_id)
                ).fetchone()[0]
                if not docs or missing or unfinished:
                    raise HttpError(409, "print_jobs_unfinished", "Confirm every document print before completing the order.")
            if status == "cancelled":
                started = conn.execute("SELECT count(*) FROM print_jobs WHERE shop_id = ? AND order_id = ? "
                                       "AND status IN ('claimed','downloading','submitting','submitted','spooler_reported','printing','completed')",
                                       (shop["id"], order_id)).fetchone()[0]
                if started:
                    raise HttpError(409, "print_already_started", "A print job has already started. Resolve or finish the print before cancelling this order.")
                conn.execute("UPDATE print_jobs SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND order_id = ? "
                             "AND status IN ('queued','paused')", (now_iso(), shop["id"], order_id))
            conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE shop_id = ? AND id = ?",
                         (status, now_iso(), shop["id"], order_id))
            log_action(conn, shop["id"], user["id"], "order.status_changed", "order", order_id, {"status": status})
            notify(conn, shop["id"], "customer", "Order update", f"Your order is now {status.replace('_', ' ')}.", order_id)
        invalidate_shop(shop["id"])
        return json_response(200, {"order": {"id": order_id, "status": status}})

    @staticmethod
    def _minutes_ago(minutes: int) -> str:
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")

    @staticmethod
    def _ist_midnight(day: date) -> str:
        return datetime.combine(day, time.min, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _date_filter(query: dict) -> tuple[str | None, str | None]:
        start, end = query.get("from", [""])[0], query.get("to", [""])[0]
        try:
            if start and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
                raise ValueError
            if end and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
                raise ValueError
            start_day = date.fromisoformat(start) if start else None
            end_day = date.fromisoformat(end) if end else None
            if start_day and end_day and start_day > end_day:
                raise ValueError
            return (Application._ist_midnight(start_day) if start_day else None,
                    Application._ist_midnight(end_day + timedelta(days=1)) if end_day else None)
        except (ValueError, OverflowError):
            raise HttpError(400, "invalid_date", "Use valid YYYY-MM-DD dates in chronological order (India time).")

    @staticmethod
    def _payment_totals(conn, shop_id: str, today: date | None = None) -> dict:
        # Historic receipts can lack confirmation timestamps. Include them in
        # lifetime collected totals but never guess which day they belong to.
        today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        start = Application._ist_midnight(today)
        end = Application._ist_midnight(today + timedelta(days=1))
        week = Application._ist_midnight(week_start)
        month = Application._ist_midnight(month_start)
        totals = dict(conn.execute("""
            SELECT
                coalesce(sum(CASE WHEN status IN ('captured','paid') THEN amount_paise ELSE 0 END),0) AS revenue_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND provider = 'razorpay' THEN amount_paise ELSE 0 END),0) AS online_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND provider = 'counter' AND coalesce(method,'cash') = 'cash' THEN amount_paise ELSE 0 END),0) AS counter_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND method = 'upi' THEN amount_paise ELSE 0 END),0) AS upi_paise,
                coalesce(sum(CASE WHEN status IN ('failed','amount_mismatch','duplicate_captured') THEN 1 ELSE 0 END),0) AS failed_count,
                coalesce(sum(CASE WHEN status = 'creation_unknown' THEN 1 ELSE 0 END),0) AS unknown_creation_count,
                coalesce(sum(CASE WHEN status = 'duplicate_captured' THEN amount_paise ELSE 0 END),0) AS payment_exception_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND paid_at IS NULL THEN amount_paise ELSE 0 END),0) AS unknown_paid_time_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND paid_at >= ? AND paid_at < ? THEN amount_paise ELSE 0 END),0) AS today_revenue_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND paid_at >= ? AND paid_at < ? THEN amount_paise ELSE 0 END),0) AS week_revenue_paise,
                coalesce(sum(CASE WHEN status IN ('captured','paid') AND paid_at >= ? AND paid_at < ? THEN amount_paise ELSE 0 END),0) AS month_revenue_paise
            FROM payments WHERE shop_id = ?
        """, (start, end, week, end, month, end, shop_id)).fetchone())
        totals.update(dict(conn.execute("""
            SELECT
                coalesce(sum(CASE WHEN status IN ('processed','completed') THEN amount_paise ELSE 0 END),0) AS refunds_paise,
                coalesce(sum(CASE WHEN status NOT IN ('processed','completed','failed','rejected') THEN amount_paise ELSE 0 END),0) AS pending_refunds_paise,
                coalesce(sum(CASE WHEN status IN ('processed','completed') AND processed_at IS NULL THEN amount_paise ELSE 0 END),0) AS unknown_refund_time_paise,
                coalesce(sum(CASE WHEN status IN ('processed','completed') AND processed_at >= ? AND processed_at < ? THEN amount_paise ELSE 0 END),0) AS today_refunds_paise,
                coalesce(sum(CASE WHEN status IN ('processed','completed') AND processed_at >= ? AND processed_at < ? THEN amount_paise ELSE 0 END),0) AS week_refunds_paise,
                coalesce(sum(CASE WHEN status IN ('processed','completed') AND processed_at >= ? AND processed_at < ? THEN amount_paise ELSE 0 END),0) AS month_refunds_paise
            FROM refunds WHERE shop_id = ?
        """, (start, end, week, end, month, end, shop_id)).fetchone()))
        # Outstanding balances are based on currently payable orders, not stale
        # provider attempts. Closed or abandoned orders stay in the history.
        totals["pending_paise"] = conn.execute(
            "SELECT coalesce(sum(total_paise),0) FROM orders WHERE shop_id = ? "
            "AND status = 'awaiting_payment' AND payment_status = 'pending'", (shop_id,)
        ).fetchone()[0]
        totals["gross_collected_paise"] = totals["revenue_paise"]
        totals["net_collected_paise"] = totals["revenue_paise"] - totals["refunds_paise"]
        for period in ("today", "week", "month"):
            totals[period + "_net_collected_paise"] = totals[period + "_revenue_paise"] - totals[period + "_refunds_paise"]
        return totals

    @staticmethod
    def _dashboard(conn, shop: dict) -> dict:
        local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
        start_utc = Application._ist_midnight(local_now.date())
        end_utc = Application._ist_midnight(local_now.date() + timedelta(days=1))
        claims = conn.execute("SELECT count(DISTINCT p.order_id) FROM payments p JOIN orders o ON o.id = p.order_id WHERE p.shop_id = ? "
                              "AND p.claimed_at IS NOT NULL AND p.status = 'pending' AND o.status = 'awaiting_payment'", (shop["id"],)).fetchone()[0]
        today_orders = conn.execute("SELECT count(*) FROM orders WHERE shop_id = ? AND created_at >= ? AND created_at < ?",
                                    (shop["id"], start_utc, end_utc)).fetchone()[0]
        total_orders = conn.execute("SELECT count(*) FROM orders WHERE shop_id = ?", (shop["id"],)).fetchone()[0]
        counts = {row["status"]: row["count"] for row in conn.execute(
            "SELECT status, count(*) AS count FROM orders WHERE shop_id = ? GROUP BY status", (shop["id"],))}
        financials = Application._payment_totals(conn, shop["id"], local_now.date())
        pending = financials["pending_paise"]
        # Most jobs share a few layouts, so the database counts each kind once.
        completed = conn.execute("SELECT count(*) AS jobs, d.page_count, d.settings_json FROM print_jobs j JOIN documents d "
                                 "ON d.id = j.document_id AND d.shop_id = j.shop_id WHERE j.shop_id = ? AND j.status = 'completed' "
                                 "GROUP BY d.page_count, d.settings_json", (shop["id"],)).fetchall()
        printed = {"pages": 0, "bw_pages": 0, "color_pages": 0, "printed_sides": 0, "physical_sheets": 0}
        from .pricing import selected_page_count
        from .layout import side_count
        for row in completed:
            settings_doc = json.loads(row["settings_json"])
            selected = selected_page_count(settings_doc.get("page_selection", "all"), row["page_count"])
            copies = settings_doc.get("copies", 1) * row["jobs"]
            pages = (selected or 0) * copies
            sides = side_count(selected or 0, settings_doc)
            sheets = (sides + 1) // 2 if settings_doc.get("sides") == "double" else sides
            printed["printed_sides"] += sides * copies
            printed["physical_sheets"] += sheets * copies
            printed["pages"] += pages
            printed["color_pages" if settings_doc.get("color") == "color" else "bw_pages"] += pages
        agents = conn.execute("SELECT count(*) FROM print_agents WHERE shop_id = ? AND revoked_at IS NULL AND status = 'online' AND last_heartbeat_at >= ?",
                              (shop["id"], Application._minutes_ago(1))).fetchone()[0]
        return {"today_orders": today_orders, "upi_claims": claims, "total_orders": total_orders, "order_status_counts": counts,
                "pending_orders": sum(counts.get(key, 0) for key in ("payment_verification", "awaiting_payment", "confirmed", "queued", "preparing_documents", "ready_for_printing")),
                "printing_orders": counts.get("printing", 0) + counts.get("partially_completed", 0),
                "completed_orders": counts.get("completed", 0), "failed_orders": counts.get("failed", 0),
                "today_revenue_paise": financials["today_revenue_paise"],
                "today_refunds_paise": financials["today_refunds_paise"],
                "today_net_collected_paise": financials["today_net_collected_paise"],
                "unknown_paid_time_paise": financials["unknown_paid_time_paise"],
                "unknown_refund_time_paise": financials["unknown_refund_time_paise"],
                "pending_amount_paise": pending, "printed": printed,
                "print_agents_online": agents, "today": local_now.date().isoformat()}

    @staticmethod
    def _report_csv(conn, shop_id: str, query: dict) -> Response:
        start, end = Application._date_filter(query)
        clauses, params = ["shop_id = ?"], [shop_id]
        if start:
            clauses.append("created_at >= ?")
            params.append(start)
        if end:
            clauses.append("created_at < ?")
            params.append(end)
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Ticket", "Customer", "Phone", "Order status", "Payment status", "Method", "Subtotal (paise)", "Tax (paise)", "Total (paise)", "Created at (UTC)"))
        for order in conn.execute("SELECT ticket, customer_name, customer_phone, status, payment_status, payment_method, subtotal_paise, tax_paise, total_paise, created_at FROM orders WHERE "
                                   + " AND ".join(clauses) + " ORDER BY created_at DESC", params):
            writer.writerow(Application._csv_safe(value) for value in order)
        return Response(200, output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8",
                        {"Content-Disposition": "attachment; filename=shop-orders.csv", "Cache-Control": "private, no-store"})

    @staticmethod
    def _payment_report_csv(conn: sqlite3.Connection, shop_id: str) -> Response:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Type", "Ticket", "Provider", "Reference", "Amount (paise)", "Status", "Reason", "Created at (UTC)", "Confirmed at (UTC)"))
        rows = conn.execute(
            "SELECT 'payment' AS entry_type, o.ticket, CASE WHEN p.method = 'upi' THEN 'upi' ELSE p.provider END, coalesce(p.provider_payment_id,p.provider_order_id,p.customer_reference,''), "
            "p.amount_paise, p.status, '', p.created_at, p.paid_at FROM payments p JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
            "WHERE p.shop_id = ? UNION ALL SELECT 'refund', o.ticket, CASE WHEN p.method = 'upi' THEN 'upi' ELSE p.provider END, coalesce(r.provider_refund_id,''), "
            "r.amount_paise, r.status, r.reason, r.created_at, r.processed_at FROM refunds r JOIN payments p ON p.id = r.payment_id AND p.shop_id = r.shop_id "
            "JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id WHERE r.shop_id = ? ORDER BY 8 DESC",
            (shop_id, shop_id),
        )
        for row in rows:
            writer.writerow(Application._csv_safe(value) for value in row)
        return Response(200, output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8",
                        {"Content-Disposition": "attachment; filename=shop-payments.csv", "Cache-Control": "private, no-store"})

    @staticmethod
    def _platform_payments_csv(conn: sqlite3.Connection) -> Response:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Received on", "Shop", "Type", "Plan", "Months", "Extra orders", "Extra pages", "Amount (INR)", "Method", "Reference", "Period start (UTC)", "Period end (UTC)", "Voided at (UTC)", "Void reason"))
        for row in conn.execute(
                "SELECT p.received_on, s.name, p.kind, coalesce(p.plan_id,''), p.months, p.orders, p.pages, printf('%.2f', p.amount_paise / 100.0), p.method, p.reference, "
                "p.period_start, p.period_end, p.voided_at, p.void_reason FROM platform_payments p JOIN shops s ON s.id = p.shop_id "
                "ORDER BY p.received_on DESC, p.created_at DESC"):
            writer.writerow(Application._csv_safe(value) for value in row)
        return Response(200, output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8",
                        {"Content-Disposition": "attachment; filename=blue-quire-income.csv", "Cache-Control": "private, no-store"})

    @staticmethod
    def _csv_safe(value):
        # Excel/LibreOffice execute formulas in CSV text cells even when quoted.
        # Prefix dangerous untrusted text with an apostrophe; preserve numeric cells.
        if isinstance(value, str) and value:
            trimmed = value.lstrip()
            if value[0] in "\t\r\n" or (trimmed and trimmed[0] in "=+-@"):
                return "'" + value
        return value

    def _super_admin_routes(self, conn, segments, method, query, headers, body) -> Response:
        user = self._user(conn, headers)
        if user["global_role"] != "super_admin":
            raise HttpError(403, "super_admin_required", "Platform administrator access is required.")
        if segments == ["shops"] and method == "GET":
            from .platform import shop_rollups
            return json_response(200, {"shops": shop_rollups(conn)})
        if segments == ["shops"] and method == "POST":
            self._csrf(user, headers)
            payload = self._json(body)
            from .accounts import create_shop
            with atomic(conn):
                shop_id, owner_id = create_shop(conn, payload.get("name", ""), payload.get("slug", ""),
                                                payload.get("owner_email", ""), payload.get("owner_password", ""),
                                                payload.get("owner_name", ""), payload.get("address", ""), payload.get("phone", ""))
                log_action(conn, shop_id, user["id"], "platform.shop_created", "shop", shop_id)
            return json_response(201, {"shop": {"id": shop_id, "owner_id": owner_id}})
        if len(segments) == 3 and segments[0] == "shops" and segments[2] == "approve" and method == "POST":
            self._csrf(user, headers)
            if not approve_shop(conn, segments[1], user["id"]):
                raise HttpError(409, "not_waiting", "This shop is not waiting for approval.")
            return json_response(200, {"approved": True})
        if len(segments) == 3 and segments[0] == "shops" and segments[2] == "owner-reset-link" and method == "POST":
            self._csrf(user, headers)
            owner = conn.execute("SELECT user_id FROM shop_members WHERE shop_id = ? AND role = 'owner' AND is_active = 1 "
                                 "ORDER BY created_at LIMIT 1", (segments[1],)).fetchone()
            if not owner:
                raise HttpError(404, "owner_not_found", "This shop has no active owner account.")
            return self._reset_link(conn, owner["user_id"], user["id"], segments[1])
        if len(segments) == 3 and segments[0] == "shops" and segments[2] in ("suspend", "activate") and method == "POST":
            self._csrf(user, headers)
            status = "suspended" if segments[2] == "suspend" else "active"
            reason = self._json(body).get("reason", "")
            if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300:
                raise ValueError("Provide a reason between 1 and 300 characters.")
            with atomic(conn):
                row = conn.execute("SELECT slug FROM shops WHERE id = ?", (segments[1],)).fetchone()
                changed = conn.execute("UPDATE shops SET status = ? WHERE id = ?", (status, segments[1])).rowcount
                if not changed:
                    raise HttpError(404, "shop_not_found", "Shop not found.")
                log_action(conn, segments[1], user["id"], f"shop.{status}", "shop", segments[1], {"reason": reason.strip()})
            invalidate_shop(segments[1], row["slug"] if row else None)
            invalidate_platform()
            return json_response(200, {"shop": {"id": segments[1], "status": status}})
        if segments == ["analytics"] and method == "GET":
            ver = CACHE.version("platform")
            analytics_key = f"super_analytics:v{ver}:{db_cache_stamp(conn)}"
            cached = CACHE.get_json(analytics_key)
            if cached is not None:
                return json_response(200, cached)
            from .platform import analytics
            conn.execute("BEGIN")
            try:
                data = analytics(conn)
            finally:
                conn.rollback()
            CACHE.set_json(analytics_key, data, ttl_seconds=15)
            return json_response(200, data)
        if segments == ["activity"] and method == "GET":
            from .platform import activity
            try:
                limit = max(1, min(200, int(query.get("limit", ["100"])[0])))
            except ValueError as exc:
                raise HttpError(400, "invalid_pagination", "Page size must be a whole number.") from exc
            cursor_raw = _decode_cursor(query.get("cursor", [""])[0], expected_len=2)
            rows = activity(conn, limit=limit + 1, cursor=(cursor_raw[0], cursor_raw[1]) if cursor_raw else None)
            has_more = len(rows) > limit
            items = rows[:limit]
            next_cursor = _encode_cursor(items[-1]["created_at"], items[-1]["id"]) if has_more and items else None
            return json_response(200, {"activity": items, "next_cursor": next_cursor, "has_more": has_more})
        if len(segments) == 3 and segments[0] == "shops" and segments[2] == "support-access" and method == "POST":
            self._csrf(user, headers)
            with atomic(conn):
                shop = conn.execute("SELECT slug FROM shops WHERE id=?", (segments[1],)).fetchone()
                if not shop:
                    raise HttpError(404, "shop_not_found", "Shop not found.")
                log_action(conn, segments[1], user["id"], "platform.support_access", "shop", segments[1])
            return json_response(200, {"slug": shop["slug"]})
        if segments == ["payments.csv"] and method == "GET":
            return self._platform_payments_csv(conn)
        try:
            if len(segments) == 3 and segments[0] == "shops" and segments[2] == "payments" and method == "POST":
                self._csrf(user, headers)
                payment = record_payment(conn, segments[1], self._json(body), user["id"])
                return json_response(201, {"payment": {key: payment[key] for key in ("id", "period_start", "period_end")}})
            if len(segments) == 3 and segments[0] == "payments" and segments[2] == "void" and method == "POST":
                self._csrf(user, headers)
                void_payment(conn, segments[1], self._json(body).get("reason", ""), user["id"])
                return json_response(200, {"voided": True})
            if len(segments) == 2 and segments[0] == "plans" and method == "PATCH":
                self._csrf(user, headers)
                update_plan(conn, segments[1], self._json(body), user["id"])
                return json_response(200, {"updated": True})
            if segments == ["billing-rules"] and method == "PATCH":
                self._csrf(user, headers)
                update_rules(conn, self._json(body), user["id"])
                return json_response(200, {"updated": True})
        except BillingNotFound as error:
            raise HttpError(404, "not_found", str(error)) from error
        raise HttpError(404, "not_found", "This platform administrator route was not found.")
