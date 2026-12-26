from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import re
import urllib.error
import urllib.request
import uuid

from . import config
from .accounts import log_action, notify, shop_settings
from .billing import record_order_usage
from .cache import invalidate_shop
from .db import atomic, atomic_operation, now_iso
from .observability import SpanKind, emit_alert, trace_span
from .printing import create_print_jobs
from .pricing import selected_page_count
from .resilience import CircuitBreaker, CircuitOpenError, retry_with_backoff
from .upi import payment_request
from .security import digest, verify_razorpay_callback, verify_razorpay_webhook

RAZORPAY_API = "https://api.razorpay.com/v1"
_RAZORPAY_BREAKER = CircuitBreaker("razorpay", failure_threshold=5, recovery_seconds=30.0)


class PaymentGatewayError(Exception):
    pass


class _GatewayTransientError(PaymentGatewayError):
    """Temporary gateway or network error eligible for breaker tracking and idempotent retry."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward merchant credentials to a different origin.
        return None


def _provider_id(value, prefix: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_]{1,96}", value))


def _razorpay_request(method: str, path: str, payload: dict | None = None,
                      extra_headers: dict[str, str] | None = None) -> dict:
    if not config.RAZORPAY_KEY_ID or not config.RAZORPAY_KEY_SECRET:
        raise PaymentGatewayError("Online payment is not configured for this installation.")
    auth = base64.b64encode(f"{config.RAZORPAY_KEY_ID}:{config.RAZORPAY_KEY_SECRET}".encode()).decode()
    body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/json", **(extra_headers or {})}
    # Only retry safe reads or requests protected by a provider idempotency key.
    is_idempotent = method.upper() == "GET" or bool(extra_headers and "X-Refund-Idempotency" in extra_headers)

    def _once() -> dict:
        request = urllib.request.Request(f"{RAZORPAY_API}{path}", data=body, method=method, headers=headers)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=15) as response:
                result = json.loads(response.read(1024 * 1024))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(65536)).get("error", {}).get("description", "")
            except Exception:
                detail = ""
            err_cls = _GatewayTransientError if exc.code >= 500 or exc.code == 429 else PaymentGatewayError
            raise err_cls(detail[:200] or "The payment provider could not process this request.") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise _GatewayTransientError("The payment provider could not confirm this request. Check the payment status before retrying.") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PaymentGatewayError("The payment provider could not confirm this request. Check the payment status before retrying.") from exc
        if not isinstance(result, dict):
            raise PaymentGatewayError("The payment provider returned an invalid response.")
        return result

    with trace_span("razorpay.request", kind=SpanKind.CLIENT, attributes={"http.method": method, "url.path": path}):
        try:
            if is_idempotent:
                return _RAZORPAY_BREAKER.call(
                    lambda: retry_with_backoff(_once, attempts=3, base_delay=0.2, max_delay=1.5, retry_on=(_GatewayTransientError,)),
                    count_failure=lambda exc: isinstance(exc, _GatewayTransientError),
                )
            return _RAZORPAY_BREAKER.call(_once, count_failure=lambda exc: isinstance(exc, _GatewayTransientError))
        except CircuitOpenError as exc:
            emit_alert("razorpay_circuit_open", "error", {"method": method, "path": path})
            raise PaymentGatewayError("The payment provider is temporarily unavailable. Please retry shortly.") from exc


def create_razorpay_attempt(conn: sqlite3.Connection, shop_id: str, order_id: str,
                            tracking_token: str, idempotency_key: str) -> dict:
    if not config.RAZORPAY_KEY_ID or not config.RAZORPAY_KEY_SECRET:
        raise PaymentGatewayError("Online payment is not configured. Choose payment at the counter.")
    if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", idempotency_key):
        raise ValueError("A valid payment request key is required.")
    with atomic(conn):
        order = conn.execute(
            "SELECT o.id, o.ticket, o.total_paise, o.payment_status, o.status, o.payment_method, s.name, s.slug "
            "FROM orders o JOIN shops s ON s.id = o.shop_id WHERE o.shop_id = ? AND o.id = ? "
            "AND o.tracking_token_hash = ? AND s.status = 'active'",
            (shop_id, order_id, digest(tracking_token)),
        ).fetchone()
        if not order:
            raise ValueError("Order not found.")
        if not config.online_checkout_allowed(order["slug"]):
            raise PaymentGatewayError("Online payment is not enabled for this shop.")
        if order["payment_status"] in ("paid", "refunded"):
            raise ValueError("This order is already paid or refunded.")
        if order["status"] != "awaiting_payment":
            raise ValueError("This order is no longer accepting payment.")
        if order["payment_method"] != "razorpay":
            raise ValueError("This order is set to payment at the counter.")
        if order["total_paise"] < 100:
            raise ValueError("Razorpay orders must be at least ₹1.00. Configure the minimum shop charge.")
        keyed = conn.execute(
            "SELECT p.* FROM payments p LEFT JOIN payment_request_keys k ON k.payment_id = p.id AND k.shop_id = p.shop_id "
            "WHERE p.shop_id = ? AND (p.idempotency_key = ? OR k.request_key = ?) LIMIT 1",
            (shop_id, idempotency_key, idempotency_key),
        ).fetchone()
        if keyed and (keyed["order_id"] != order_id or keyed["provider"] != "razorpay"):
            raise ValueError("This payment request key belongs to a different order.")
        # Razorpay Orders bind a single successful payment. Reuse the same
        # provider order even when the browser supplies a fresh retry key.
        prior = conn.execute(
            "SELECT * FROM payments WHERE shop_id = ? AND order_id = ? AND provider = 'razorpay' ORDER BY created_at",
            (shop_id, order_id),
        ).fetchall()
        if len(prior) > 1:
            raise PaymentGatewayError("This ticket has multiple existing online payment attempts. The shop must reconcile them before retrying.")
        if prior:
            existing = prior[0]
            if existing["amount_paise"] != order["total_paise"] or existing["status"] in (
                    "captured", "duplicate_captured", "amount_mismatch", "authorized"):
                raise PaymentGatewayError("An earlier payment needs verification. Check your tracking page or contact the shop before retrying.")
            if not existing["provider_order_id"]:
                raise PaymentGatewayError("The previous online payment order is being prepared or has an uncertain result. Contact the shop before retrying.")
            conn.execute("INSERT OR IGNORE INTO payment_request_keys(shop_id, request_key, payment_id) VALUES (?, ?, ?)",
                         (shop_id, idempotency_key, existing["id"]))
            return {"payment_id": existing["id"], "razorpay_order_id": existing["provider_order_id"],
                    "amount": existing["amount_paise"], "currency": "INR", "key_id": config.RAZORPAY_KEY_ID,
                    "shop_name": order["name"], "ticket": order["ticket"]}
        payment_id = str(uuid.uuid4())
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO payments(id, shop_id, order_id, provider, amount_paise, status, idempotency_key, created_at, updated_at) "
            "VALUES (?, ?, ?, 'razorpay', ?, 'creating', ?, ?, ?)",
            (payment_id, shop_id, order_id, order["total_paise"], idempotency_key, timestamp, timestamp),
        )
        conn.execute("INSERT INTO payment_request_keys(shop_id, request_key, payment_id) VALUES (?, ?, ?)",
                     (shop_id, idempotency_key, payment_id))
    # No SQLite write lock held while contacting the remote payment service.
    try:
        remote = _razorpay_request("POST", "/orders", {
            "amount": order["total_paise"], "currency": "INR", "receipt": payment_id.replace("-", ""),
            "partial_payment": False, "notes": {"ticket": order["ticket"]},
        })
        if remote.get("amount") != order["total_paise"] or remote.get("currency") != "INR" \
                or not _provider_id(remote.get("id"), "order_"):
            raise PaymentGatewayError("The payment provider order did not match the expected amount.")
    except PaymentGatewayError:
        # Retain the reservation. Timeout or malformed response does not
        # prove the provider order wasn't created; issuing another may double bill.
        with atomic(conn):
            conn.execute("UPDATE payments SET status = 'creation_unknown', updated_at = ? WHERE id = ? AND status = 'creating'",
                         (now_iso(), payment_id))
            notify(conn, shop_id, "owner", "Online payment needs reconciliation",
                   "Confirm the provider order matching the local payment reference before re-enabling checkout for this ticket.", order_id)
        raise PaymentGatewayError("The online payment order could not be confirmed. Contact the shop before retrying or paying again.")
    with atomic(conn):
        conn.execute(
            "UPDATE payments SET provider_order_id = ?, status = 'pending', updated_at = ? WHERE id = ? AND status = 'creating'",
            (remote["id"], now_iso(), payment_id),
        )
        log_action(conn, shop_id, None, "payment.order_created", "payment", payment_id,
                   {"provider_order_id": remote["id"]})
        current = conn.execute("SELECT status, payment_status FROM orders WHERE id = ? AND shop_id = ?",
                               (order_id, shop_id)).fetchone()
    if not current or current["status"] != "awaiting_payment" or current["payment_status"] != "pending":
        raise ValueError("This order is no longer accepting payment.")
    return {"payment_id": payment_id, "razorpay_order_id": remote["id"], "amount": order["total_paise"],
            "currency": "INR", "key_id": config.RAZORPAY_KEY_ID, "shop_name": order["name"],
            "ticket": order["ticket"]}


def _capture(conn: sqlite3.Connection, payment: sqlite3.Row, provider_payment_id: str) -> str:
    if not _provider_id(provider_payment_id, "pay_"):
        raise ValueError("Invalid provider payment reference.")
    recorded = conn.execute(
        "SELECT * FROM payments WHERE provider = 'razorpay' AND provider_payment_id = ?", (provider_payment_id,)
    ).fetchone()
    if recorded and recorded["id"] != payment["id"]:
        if recorded["shop_id"] == payment["shop_id"] and recorded["order_id"] == payment["order_id"] \
                and recorded["status"] == "duplicate_captured":
            return "duplicate_captured"
        if recorded["status"] in ("captured", "duplicate_captured"):
            raise ValueError("Payment is already recorded against a different transaction.")
    if payment["status"] in ("captured", "duplicate_captured"):
        if payment["provider_payment_id"] == provider_payment_id:
            return "already_paid" if payment["status"] == "captured" else "duplicate_captured"
        # A provider should capture only one payment for each order. If it
        # nevertheless reports another capture, keep the original receipt and
        # create a separate review record instead of replacing the first ID.
        if recorded:
            raise ValueError("Payment is already recorded against a different transaction.")
        timestamp = now_iso()
        conn.execute(
            "INSERT INTO payments(id,shop_id,order_id,provider,provider_payment_id,amount_paise,status,"
            "idempotency_key,created_at,updated_at,paid_at) VALUES (?,?,?,'razorpay',?,?,'duplicate_captured',?,?,?,?)",
            (str(uuid.uuid4()), payment["shop_id"], payment["order_id"], provider_payment_id,
             payment["amount_paise"], "duplicate-capture:" + provider_payment_id, timestamp, timestamp, timestamp),
        )
        notify(conn, payment["shop_id"], "owner", "Possible duplicate payment",
               "A second capture was reported for an already recorded provider order. Review both transactions in Razorpay.", payment["order_id"])
        return "duplicate_captured"
    if recorded and recorded["id"] != payment["id"]:
        raise ValueError("Payment is already recorded against a different transaction.")
    order = conn.execute("SELECT payment_status, status, total_paise FROM orders WHERE shop_id = ? AND id = ?",
                         (payment["shop_id"], payment["order_id"])).fetchone()
    if not order or payment["amount_paise"] != order["total_paise"]:
        raise ValueError("Payment could not be linked to this order's expected total.")
    if order["payment_status"] in ("paid", "refunded"):
        conn.execute("UPDATE payments SET status = 'duplicate_captured', provider_payment_id = ?, updated_at = ?, paid_at = coalesce(paid_at, ?) WHERE id = ?",
                     (provider_payment_id, now_iso(), now_iso(), payment["id"]))
        notify(conn, payment["shop_id"], "owner", "Possible duplicate payment",
               "A second payment was captured for an order already marked paid; review the payment and refund if needed.", payment["order_id"])
        return "duplicate_captured"
    conn.execute(
        "UPDATE payments SET status = 'captured', provider_payment_id = ?, verified_by = coalesce(verified_by, 'razorpay'), "
        "verification_note = NULL, updated_at = ?, paid_at = coalesce(paid_at, ?) WHERE id = ?",
        (provider_payment_id, now_iso(), now_iso(), payment["id"]),
    )
    if order["status"] != "awaiting_payment":
        # Late capture can never reactivate a cancelled/non-payable ticket.
        conn.execute("UPDATE orders SET payment_status = 'paid', updated_at = ? WHERE shop_id = ? AND id = ?",
                     (now_iso(), payment["shop_id"], payment["order_id"]))
        notify(conn, payment["shop_id"], "owner", "Payment received for a closed order",
               "A payment completed after this ticket stopped accepting payments. Review the payment and refund if appropriate.", payment["order_id"])
        invalidate_shop(payment["shop_id"])
        return "paid_cancelled"
    conn.execute("UPDATE orders SET payment_status = 'paid', status = 'confirmed', updated_at = ? WHERE shop_id = ? AND id = ?",
                 (now_iso(), payment["shop_id"], payment["order_id"]))
    record_order_usage(conn, payment["shop_id"], payment["order_id"])
    notify(conn, payment["shop_id"], "owner", "Payment received", "A print order has been paid and is ready for review.", payment["order_id"])
    _queue_automatic_if_allowed(conn, payment["shop_id"], payment["order_id"])
    invalidate_shop(payment["shop_id"])
    return "paid"


def _queue_automatic_if_allowed(
    conn: sqlite3.Connection, shop_id: str, order_id: str, *,
    force_dispatch: bool = False, actor_id: str | None = None,
) -> None:
    if not conn.execute("SELECT 1 FROM shops WHERE id = ? AND status = 'active'", (shop_id,)).fetchone():
        return
    settings = shop_settings(conn, shop_id)
    printing = settings["printing"]
    use_auto = bool(printing.get("mode") == "automatic" and printing.get("automatic_enabled"))
    if not force_dispatch and (not use_auto or printing.get("manual_approval", True)):
        return
    documents = conn.execute("SELECT page_count, needs_review, settings_json FROM documents WHERE shop_id = ? AND order_id = ?",
                             (shop_id, order_id)).fetchall()
    from .layout import artifact_page_count, side_count
    try:
        if any(row["needs_review"] or row["page_count"] is None for row in documents):
            return
        requires_review = False
        if use_auto:
            for row in documents:
                doc_cfg = json.loads(row["settings_json"])
                if doc_cfg.get("color") == "color" and printing.get("approve_color", True):
                    requires_review = True
                    break
                pages = selected_page_count(doc_cfg.get("page_selection", "all"), row["page_count"]) or 0
                output_pages = artifact_page_count(side_count(pages, doc_cfg), doc_cfg) * doc_cfg.get("copies", 1)
                if output_pages >= printing.get("large_job_pages", 100) and printing.get("approve_large_jobs", True):
                    requires_review = True
                    break
            if requires_review and not (force_dispatch and actor_id):
                notify(conn, shop_id, "owner", "Print approval required",
                       "A paid order has color or high-page-count print settings that need owner approval before automatic printing.", order_id)
                return
        method = "automatic" if use_auto else "manual"
        create_print_jobs(
            conn, shop_id, order_id, method, actor_id, settings,
            risk_confirmed=bool(use_auto and force_dispatch and actor_id),
        )
    except (ValueError, TypeError, KeyError) as error:
        # A printing configuration or document problem must never roll back payment.
        notify(conn, shop_id, "owner", "Print job could not be queued automatically", str(error)[:400], order_id)


def verify_callback(conn: sqlite3.Connection, shop_id: str, order_id: str, tracking_token: str,
                    provider_order_id: str, provider_payment_id: str, signature: str) -> dict:
    if not _provider_id(provider_order_id, "order_") or not _provider_id(provider_payment_id, "pay_"):
        raise ValueError("Payment could not be verified. The order remains unpaid.")
    if not verify_razorpay_callback(provider_order_id, provider_payment_id, signature, config.RAZORPAY_KEY_SECRET):
        raise ValueError("Payment could not be verified. The order remains unpaid.")
    payment = conn.execute(
        "SELECT * FROM payments WHERE shop_id = ? AND order_id = ? AND provider_order_id = ? AND provider = 'razorpay'",
        (shop_id, order_id, provider_order_id),
    ).fetchone()
    order = conn.execute(
        "SELECT id, ticket, total_paise FROM orders WHERE shop_id = ? AND id = ? AND tracking_token_hash = ?",
        (shop_id, order_id, digest(tracking_token)),
    ).fetchone()
    if not payment or not order:
        raise ValueError("Payment could not be linked to this order.")
    remote = _razorpay_request("GET", f"/payments/{provider_payment_id}")
    if (remote.get("id", provider_payment_id) != provider_payment_id or remote.get("order_id") != provider_order_id or remote.get("amount") != order["total_paise"]
            or remote.get("currency") != "INR" or remote.get("status") != "captured"):
        raise ValueError("The payment is not captured for the expected amount. The order remains unpaid.")
    with atomic(conn):
        current = conn.execute(
            "SELECT * FROM payments WHERE shop_id = ? AND order_id = ? AND provider_order_id = ? AND provider = 'razorpay'",
            (shop_id, order_id, provider_order_id),
        ).fetchone()
        current_order = conn.execute(
            "SELECT * FROM orders WHERE shop_id = ? AND id = ? AND tracking_token_hash = ?",
            (shop_id, order_id, digest(tracking_token)),
        ).fetchone()
        if not current or not current_order or current["amount_paise"] != current_order["total_paise"]:
            raise ValueError("Payment could not be linked to this order.")
        result = _capture(conn, current, provider_payment_id)
    return {"ticket": order["ticket"], "payment_status": "paid" if result in ("paid", "already_paid", "paid_cancelled") else result}


def _refresh_refund_total(conn: sqlite3.Connection, payment_id: str) -> None:
    payment = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if not payment or payment["status"] not in ("captured", "paid"):
        return
    totals = conn.execute(
        "SELECT coalesce(sum(amount_paise),0) FROM refunds WHERE payment_id = ? AND status IN ('processed','completed')",
        (payment_id,),
    ).fetchone()[0]
    if totals < payment["amount_paise"]:
        return
    conn.execute("UPDATE orders SET payment_status = 'refunded', updated_at = ? WHERE shop_id = ? AND id = ?",
                 (now_iso(), payment["shop_id"], payment["order_id"]))
    # A fully refunded ticket must never be started by a queued worker.
    conn.execute("UPDATE print_jobs SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND order_id = ? "
                 "AND status IN ('queued','paused','claimed','downloading')", (now_iso(), payment["shop_id"], payment["order_id"]))
    started = conn.execute(
        "SELECT 1 FROM print_jobs WHERE shop_id = ? AND order_id = ? "
        "AND status IN ('claimed','downloading','submitting','submitted','spooler_reported','printing','completed') LIMIT 1",
        (payment["shop_id"], payment["order_id"]),
    ).fetchone()
    if not started:
        conn.execute("UPDATE orders SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND id = ? "
                     "AND status NOT IN ('completed','cancelled')",
                     (now_iso(), payment["shop_id"], payment["order_id"]))


def _refund_webhook(conn: sqlite3.Connection, event_type: str, entity: dict) -> str:
    provider_id = entity.get("id")
    if not _provider_id(provider_id, "rfnd_"):
        return "ignored"
    matches = conn.execute("SELECT * FROM refunds WHERE provider_refund_id = ? LIMIT 2", (provider_id,)).fetchall()
    if len(matches) > 1:
        # Legacy duplicate references must be reconciled by an operator rather
        # than assigning a provider refund to an arbitrary customer.
        for candidate in matches:
            notify(conn, candidate["shop_id"], "owner", "Refund reference needs review",
                   "Multiple records use the same provider refund reference; reconcile in the payment dashboard.")
        return "mismatch"
    refund = matches[0] if matches else None
    # A verified provider event can arrive before the API response was persisted.
    if not refund:
        notes = entity.get("notes")
        local_id = notes.get("shop_refund_id") if isinstance(notes, dict) else None
        if isinstance(local_id, str) and _provider_id(entity.get("payment_id"), "pay_"):
            refund = conn.execute(
                "SELECT r.* FROM refunds r JOIN payments p ON p.id = r.payment_id AND p.shop_id = r.shop_id "
                "WHERE r.id = ? AND p.provider = 'razorpay' AND p.provider_payment_id = ? AND r.amount_paise = ? "
                "AND r.provider_refund_id IS NULL AND r.status = 'processing'",
                (local_id, entity["payment_id"], entity.get("amount")),
            ).fetchone()
    if not refund:
        return "unmatched"
    payment = conn.execute("SELECT * FROM payments WHERE id = ? AND shop_id = ?", (refund["payment_id"], refund["shop_id"])).fetchone()
    if not payment or payment["provider"] != "razorpay" \
            or ("payment_id" in entity and entity["payment_id"] != payment["provider_payment_id"]) \
            or ("amount" in entity and entity["amount"] != refund["amount_paise"]):
        return "mismatch"
    if refund["status"] in ("processed", "completed"):
        return "processed"  # Late failures never roll back money received back by the customer.
    status = "processed" if event_type == "refund.processed" else "failed"
    conn.execute("UPDATE refunds SET provider_refund_id = ?, status = ?, processed_at = coalesce(processed_at, ?) WHERE id = ?",
                 (provider_id, status, now_iso() if status == "processed" else None, refund["id"]))
    if status == "processed":
        _refresh_refund_total(conn, refund["payment_id"])
    return status


def process_webhook(conn: sqlite3.Connection, raw_body: bytes, signature: str, event_id: str | None) -> str:
    if not verify_razorpay_webhook(raw_body, signature, config.RAZORPAY_WEBHOOK_SECRET):
        raise ValueError("Invalid payment webhook signature.")
    if not isinstance(event_id, str) or not event_id or len(event_id) > 200:
        raise ValueError("Missing payment webhook event ID.")
    try:
        event = json.loads(raw_body)
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            raise ValueError("Invalid payment webhook body.")
        event_type = event["event"]
        payload = event.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("Invalid payment webhook body.")
        def entity(name):
            container = payload.get(name, {})
            result = container.get("entity", {}) if isinstance(container, dict) else {}
            return result if isinstance(result, dict) else {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("Invalid payment webhook body.") from exc
    with atomic(conn):
        inserted = conn.execute(
            "INSERT OR IGNORE INTO webhook_events(event_id, event_type, received_at) VALUES (?, ?, ?)",
            (event_id, event_type[:100], now_iso()),
        ).rowcount
        if not inserted:
            return "duplicate"
        if event_type in ("refund.processed", "refund.failed"):
            result = _refund_webhook(conn, event_type, entity("refund"))
        elif event_type in ("payment.captured", "order.paid", "payment.failed", "payment.authorized"):
            p = entity("payment")
            provider_order_id, provider_payment_id = p.get("order_id"), p.get("id")
            if not _provider_id(provider_order_id, "order_") or not _provider_id(provider_payment_id, "pay_"):
                result = "ignored"
            else:
                payment = conn.execute(
                    "SELECT * FROM payments WHERE provider = 'razorpay' AND provider_order_id = ?", (provider_order_id,)
                ).fetchone()
                if not payment:
                    result = "unmatched"
                else:
                    order = conn.execute("SELECT total_paise FROM orders WHERE shop_id = ? AND id = ?",
                                         (payment["shop_id"], payment["order_id"])).fetchone()
                    immutable = payment["status"] in ("captured", "duplicate_captured")
                    if not order or p.get("amount") != order["total_paise"] or p.get("amount") != payment["amount_paise"] \
                            or p.get("currency") != "INR":
                        if not immutable:
                            conn.execute("UPDATE payments SET status = 'amount_mismatch', updated_at = ? WHERE id = ?",
                                         (now_iso(), payment["id"]))
                        log_action(conn, payment["shop_id"], None, "payment.amount_mismatch", "payment", payment["id"])
                        notify(conn, payment["shop_id"], "owner", "Payment amount requires review",
                               "A provider event did not match the order's amount or currency. Verify the transaction before fulfillment.", payment["order_id"])
                        result = "mismatch"
                    elif event_type in ("payment.captured", "order.paid") and p.get("status") == "captured":
                        result = _capture(conn, payment, provider_payment_id)
                    elif immutable or payment["status"] == "amount_mismatch":
                        result = "ignored"
                    elif event_type == "payment.failed" and (
                            payment["status"] != "authorized" or payment["provider_payment_id"] == provider_payment_id):
                        conn.execute("UPDATE payments SET status = 'failed', provider_payment_id = ?, updated_at = ? WHERE id = ?",
                                     (provider_payment_id, now_iso(), payment["id"]))
                        result = "failed"
                    elif event_type == "payment.authorized":
                        conn.execute("UPDATE payments SET status = 'authorized', provider_payment_id = ?, updated_at = ? WHERE id = ?",
                                     (provider_payment_id, now_iso(), payment["id"]))
                        result = "authorized"
                    else:
                        result = "ignored"
        else:
            result = "ignored"
        conn.execute("UPDATE webhook_events SET processed_at = ? WHERE event_id = ?", (now_iso(), event_id))
        return result


def _clean_utr(reference, *, required: bool = False) -> str:
    reference = "" if reference is None else reference
    if not isinstance(reference, str) or not re.fullmatch(r"(?:[A-Za-z0-9]{6,40})?", reference.strip()):
        raise ValueError("Enter the UPI transaction ID using letters and numbers only, or leave it empty.")
    cleaned = reference.strip()
    if required and not cleaned:
        raise ValueError("Enter your 6-40 character UPI transaction / UTR reference ID so the shop can verify your payment.")
    return cleaned


def _ensure_unique_utr(conn: sqlite3.Connection, shop_id: str, order_id: str, reference: str) -> None:
    cleaned = reference.strip()
    if not cleaned:
        return
    conflict = conn.execute(
        "SELECT p.order_id, o.ticket FROM payments p "
        "JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
        "WHERE p.shop_id = ? AND p.order_id != ? AND upper(trim(coalesce(p.customer_reference, ''))) = ? "
        "AND (p.status IN ('paid', 'captured') OR (p.status = 'pending' AND o.status != 'cancelled')) "
        "LIMIT 1",
        (shop_id, order_id, cleaned.upper()),
    ).fetchone()
    if conflict:
        raise ValueError(
            f"This UPI transaction ID is already linked to order {conflict['ticket']}. "
            "Check your payment app and enter the unique UTR for this order."
        )


def _paise_from_webhook(payload: dict) -> int:
    if "amount_paise" in payload and payload["amount_paise"] is not None:
        raw = payload["amount_paise"]
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise ValueError("Webhook amount_paise must be a positive integer.")
        return raw
    if "amount" in payload and payload["amount"] is not None:
        from decimal import Decimal, InvalidOperation
        raw = payload["amount"]
        if isinstance(raw, bool):
            raise ValueError("Webhook amount is invalid.")
        try:
            paise = int((Decimal(str(raw).strip()) * 100).to_integral_value())
        except (InvalidOperation, ValueError) as error:
            raise ValueError("Webhook amount must be a valid INR amount.") from error
        if paise <= 0:
            raise ValueError("Webhook amount must be positive.")
        return paise
    raise ValueError("Webhook payload must include amount_paise or amount.")


@atomic_operation
def mark_counter_paid(
    conn: sqlite3.Connection, shop_id: str, order_id: str, actor_id: str,
    method: str | None = None, reference: str | None = None, accept_and_print: bool = False,
) -> dict:
    """Staff confirm money they received themselves, as cash or in the shop's own UPI account."""
    order = conn.execute("SELECT id, ticket, payment_status, payment_method, status FROM orders WHERE shop_id = ? AND id = ?",
                         (shop_id, order_id)).fetchone()
    if not order:
        raise ValueError("Order not found.")
    if order["payment_method"] not in ("counter", "upi"):
        raise ValueError("This order is not configured for counter payment.")
    method = method or ("upi" if order["payment_method"] == "upi" else "cash")
    if method not in ("cash", "upi"):
        raise ValueError("Choose whether the customer paid by cash or UPI.")
    clean_ref = _clean_utr(reference, required=False)
    if order["status"] == "cancelled":
        raise ValueError("A cancelled order cannot receive a counter payment.")
    if order["payment_status"] == "refunded":
        raise ValueError("A fully refunded order cannot be marked paid again.")
    if order["payment_status"] == "paid":
        return dict(order)
    if order["status"] != "awaiting_payment":
        raise ValueError("This order is not currently accepting payment.")
    if clean_ref:
        _ensure_unique_utr(conn, shop_id, order_id, clean_ref)
    timestamp = now_iso()
    changed = conn.execute(
        "UPDATE payments SET status = 'paid', method = ?, "
        "customer_reference = coalesce(nullif(?, ''), customer_reference), "
        "verified_by = ?, verification_note = NULL, updated_at = ?, paid_at = coalesce(paid_at, ?) "
        "WHERE shop_id = ? AND order_id = ? AND provider = 'counter' AND status = 'pending' "
        "AND amount_paise = (SELECT total_paise FROM orders WHERE id = ? AND shop_id = ?)",
        (method, clean_ref, f"staff:{actor_id}", timestamp, timestamp, shop_id, order_id, order_id, shop_id),
    ).rowcount
    if changed != 1:
        raise ValueError("The counter payment record is missing or does not match the order total.")
    conn.execute("UPDATE orders SET payment_status = 'paid', status = 'confirmed', updated_at = ? WHERE shop_id = ? AND id = ?",
                 (timestamp, shop_id, order_id))
    record_order_usage(conn, shop_id, order_id)
    log_action(
        conn, shop_id, actor_id, "payment.counter_received", "order", order_id,
        {"method": method, **({"reference": clean_ref} if clean_ref else {}), "accept_and_print": bool(accept_and_print)},
    )
    notify(conn, shop_id, "owner", "UPI payment recorded" if method == "upi" else "Counter payment recorded", f"{order['ticket']} is now paid.", order_id)
    _queue_automatic_if_allowed(
        conn, shop_id, order_id,
        force_dispatch=bool(accept_and_print),
        actor_id=actor_id if accept_and_print else None,
    )
    invalidate_shop(shop_id)
    refreshed_status = conn.execute("SELECT status FROM orders WHERE shop_id = ? AND id = ?", (shop_id, order_id)).fetchone()["status"]
    return {**dict(order), "payment_status": "paid", "status": refreshed_status}


def upi_request(conn: sqlite3.Connection, shop_id: str, order: dict) -> dict | None:
    """What the customer needs to pay an open UPI order, or None when UPI does not apply."""
    if order["payment_method"] != "upi" or order["status"] != "awaiting_payment" or order["payment_status"] != "pending":
        return None
    upi_id = shop_settings(conn, shop_id)["general"].get("upi_id")
    if not upi_id:
        return None
    name = conn.execute("SELECT name FROM shops WHERE id = ?", (shop_id,)).fetchone()["name"]
    return payment_request(upi_id, name, order["total_paise"], order["ticket"], txn_ref=order["ticket"])


@atomic_operation
def report_upi_payment(conn: sqlite3.Connection, shop_id: str, ticket: str, tracking_token: str, reference) -> None:
    """The customer says they paid. This only tells the shop to look; it never marks the order paid."""
    general = shop_settings(conn, shop_id)["general"]
    cleaned = _clean_utr(reference, required=bool(general.get("require_upi_reference")))
    row = conn.execute(
        "SELECT p.id, p.claimed_at, p.verification_note, o.id AS order_id, o.ticket, o.total_paise FROM orders o "
        "JOIN payments p ON p.order_id = o.id AND p.shop_id = o.shop_id "
        "WHERE o.shop_id = ? AND o.ticket = ? AND o.tracking_token_hash = ? AND o.payment_method = 'upi' "
        "AND o.status = 'awaiting_payment' AND p.provider = 'counter' AND p.status = 'pending'",
        (shop_id, ticket, digest(tracking_token))).fetchone()
    if not row:
        raise ValueError("This order is not waiting for a UPI payment.")
    if cleaned:
        _ensure_unique_utr(conn, shop_id, row["order_id"], cleaned)
    timestamp = now_iso()
    first_claim = not row["claimed_at"] or bool(row["verification_note"])
    conn.execute(
        "UPDATE payments SET claimed_at = ?, customer_reference = coalesce(nullif(?, ''), customer_reference), "
        "verification_note = NULL, updated_at = ? WHERE id = ?",
        (timestamp if first_claim else row["claimed_at"], cleaned, timestamp, row["id"]),
    )
    if first_claim:
        detail = f" UTR {cleaned}." if cleaned else ""
        notify(conn, shop_id, "owner", "Check a UPI payment", f"{row['ticket']}: the customer says they paid "
               f"₹{row['total_paise'] / 100:.2f}.{detail} Check your UPI app, then confirm it.", row["order_id"])


@atomic_operation
def reject_payment_claim(
    conn: sqlite3.Connection, shop_id: str, order_id: str, actor_id: str, reason: str = "",
) -> dict:
    """Reject an unverified UPI claim so the customer can correct their UTR or pay cash at counter."""
    clean_reason = " ".join(str(reason or "").split())[:240]
    if not clean_reason:
        clean_reason = "Payment could not be verified in the shop UPI app. Check your UTR or pay cash at the counter."
    row = conn.execute(
        "SELECT p.id, p.customer_reference, o.id AS order_id, o.ticket, o.status, o.payment_status, o.payment_method "
        "FROM orders o JOIN payments p ON p.order_id = o.id AND p.shop_id = o.shop_id "
        "WHERE o.shop_id = ? AND o.id = ? AND p.provider = 'counter' AND p.status = 'pending'",
        (shop_id, order_id),
    ).fetchone()
    if not row or row["status"] != "awaiting_payment" or row["payment_status"] != "pending":
        raise ValueError("Only an awaiting payment claim can be rejected.")
    timestamp = now_iso()
    conn.execute(
        "UPDATE payments SET claimed_at = NULL, customer_reference = NULL, verified_by = NULL, "
        "verification_note = ?, updated_at = ? WHERE id = ?",
        (clean_reason, timestamp, row["id"]),
    )
    log_action(
        conn, shop_id, actor_id, "payment.claim_rejected", "order", order_id,
        {"reason": clean_reason, "rejected_reference": row["customer_reference"]},
    )
    notify(conn, shop_id, "owner", "UPI claim rejected", f"{row['ticket']}: marked unverified ({clean_reason}).", order_id)
    invalidate_shop(shop_id)
    return {"id": row["order_id"], "ticket": row["ticket"], "status": row["status"], "verification_note": clean_reason}


@atomic_operation
def verify_upi_webhook(conn: sqlite3.Connection, shop_id: str, raw_body: bytes, signature: str) -> dict:
    """Verify a shop-configured HMAC-signed UPI credit alert and auto-dispatch the print request."""
    secret = (shop_settings(conn, shop_id)["general"].get("upi_webhook_secret") or "").strip()
    if not secret:
        raise PermissionError("UPI webhook verification is not configured for this shop.")
    sig = (signature or "").strip()
    if sig.lower().startswith("sha256="):
        sig = sig[7:].strip()
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(sig.lower(), expected.lower()):
        raise PermissionError("Invalid UPI webhook signature.")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Webhook payload must be valid JSON.") from error
    if not isinstance(payload, dict):
        raise ValueError("Webhook payload must be a JSON object.")
    event_status = str(payload.get("status") or "credited").strip().lower()
    if event_status not in ("paid", "captured", "success", "credited"):
        return {"matched": False, "result": "ignored"}
    raw_ref = payload.get("utr") if payload.get("utr") is not None else (
        payload.get("reference") if payload.get("reference") is not None else payload.get("transaction_id")
    )
    clean_ref = _clean_utr(raw_ref, required=True)
    amount_paise = _paise_from_webhook(payload)
    ticket_hint = str(payload.get("ticket") or payload.get("order_ticket") or payload.get("note") or "").strip()
    existing = conn.execute(
        "SELECT p.order_id, p.status, o.ticket FROM payments p JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
        "WHERE p.shop_id = ? AND (upper(trim(coalesce(p.customer_reference, ''))) = ? OR p.provider_payment_id = ?) "
        "AND p.status IN ('paid', 'captured') LIMIT 1",
        (shop_id, clean_ref.upper(), f"upi:{clean_ref.upper()}"),
    ).fetchone()
    if existing:
        if ticket_hint and existing["ticket"].upper() != ticket_hint.upper():
            raise ValueError(f"UTR {clean_ref} was already used for order {existing['ticket']}.")
        return {"matched": True, "result": "already_paid", "order_id": existing["order_id"], "ticket": existing["ticket"]}
    if ticket_hint:
        rows = conn.execute(
            "SELECT p.id, p.order_id, p.claimed_at, o.ticket, o.total_paise FROM orders o "
            "JOIN payments p ON p.order_id = o.id AND p.shop_id = o.shop_id "
            "WHERE o.shop_id = ? AND upper(o.ticket) = ? AND o.payment_method = 'upi' "
            "AND o.status = 'awaiting_payment' AND p.provider = 'counter' AND p.status = 'pending'",
            (shop_id, ticket_hint.upper()),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT p.id, p.order_id, p.claimed_at, o.ticket, o.total_paise FROM orders o "
            "JOIN payments p ON p.order_id = o.id AND p.shop_id = o.shop_id "
            "WHERE o.shop_id = ? AND upper(trim(coalesce(p.customer_reference, ''))) = ? "
            "AND o.payment_method = 'upi' AND o.status = 'awaiting_payment' AND p.provider = 'counter' AND p.status = 'pending'",
            (shop_id, clean_ref.upper()),
        ).fetchall()
    if not rows:
        return {"matched": False, "result": "unmatched"}
    if len(rows) > 1:
        return {"matched": False, "result": "ambiguous"}
    row = rows[0]
    if row["total_paise"] != amount_paise:
        timestamp = now_iso()
        note = (
            f"UPI credit mismatch: received ₹{amount_paise / 100:.2f}, "
            f"expected ₹{row['total_paise'] / 100:.2f} (UTR {clean_ref})."
        )
        conn.execute(
            "UPDATE payments SET verification_note = ?, updated_at = ? WHERE id = ?",
            (note[:240], timestamp, row["id"]),
        )
        notify(conn, shop_id, "owner", "UPI amount mismatch", f"{row['ticket']}: {note}", row["order_id"])
        invalidate_shop(shop_id)
        return {
            "matched": False, "result": "amount_mismatch",
            "order_id": row["order_id"], "ticket": row["ticket"],
            "expected_paise": row["total_paise"], "received_paise": amount_paise,
        }
    _ensure_unique_utr(conn, shop_id, row["order_id"], clean_ref)
    timestamp = now_iso()
    changed = conn.execute(
        "UPDATE payments SET status = 'paid', method = 'upi', customer_reference = ?, provider_payment_id = ?, "
        "verified_by = 'upi_webhook', verification_note = NULL, claimed_at = coalesce(claimed_at, ?), "
        "paid_at = coalesce(paid_at, ?), updated_at = ? "
        "WHERE id = ? AND shop_id = ? AND status = 'pending'",
        (clean_ref, f"upi:{clean_ref.upper()}", timestamp, timestamp, timestamp, row["id"], shop_id),
    ).rowcount
    if changed != 1:
        return {"matched": False, "result": "conflict"}
    conn.execute(
        "UPDATE orders SET payment_status = 'paid', status = 'confirmed', updated_at = ? WHERE shop_id = ? AND id = ?",
        (timestamp, shop_id, row["order_id"]),
    )
    record_order_usage(conn, shop_id, row["order_id"])
    log_action(
        conn, shop_id, None, "payment.upi_webhook_verified", "order", row["order_id"],
        {"reference": clean_ref, "amount_paise": amount_paise},
    )
    notify(conn, shop_id, "owner", "UPI payment verified", f"{row['ticket']} verified via UPI webhook (UTR {clean_ref}).", row["order_id"])
    _queue_automatic_if_allowed(conn, shop_id, row["order_id"], force_dispatch=True)
    invalidate_shop(shop_id)
    refreshed = conn.execute("SELECT status FROM orders WHERE shop_id = ? AND id = ?", (shop_id, row["order_id"])).fetchone()
    return {
        "matched": True, "result": "paid", "order_id": row["order_id"],
        "ticket": row["ticket"], "status": refreshed["status"] if refreshed else "confirmed",
    }



def create_refund(conn: sqlite3.Connection, shop_id: str, order_id: str, amount_paise: int,
                  reason: str, idempotency_key: str, actor_id: str) -> dict:
    if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise <= 0:
        raise ValueError("Refund amount must be a positive whole number of paise.")
    if not isinstance(reason, str):
        raise ValueError("Refund reason must be text.")
    reason = reason.strip()
    if len(reason) > 240:
        raise ValueError("Refund reason must be 240 characters or fewer.")
    if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,36}", idempotency_key):
        raise ValueError("Refund request key must contain 10 to 36 letters, numbers, hyphens, or underscores.")

    with atomic(conn):
        existing = conn.execute("SELECT * FROM refunds WHERE shop_id = ? AND idempotency_key = ?",
                                (shop_id, idempotency_key)).fetchone()
        if existing:
            refund = dict(existing)
            if refund["amount_paise"] != amount_paise or refund["reason"] != reason:
                raise ValueError("This refund request key was already used with different details.")
            payment = conn.execute("SELECT * FROM payments WHERE shop_id = ? AND id = ?",
                                   (shop_id, refund["payment_id"])).fetchone()
            if not payment or payment["order_id"] != order_id:
                raise ValueError("The payment record for this refund is unavailable.")
        else:
            payment = conn.execute(
                "SELECT p.* FROM payments p JOIN orders o ON o.id = p.order_id AND o.shop_id = p.shop_id "
                "WHERE p.shop_id = ? AND p.order_id = ? AND o.payment_status = 'paid' "
                "AND p.status IN ('captured','paid') ORDER BY CASE p.provider WHEN 'razorpay' THEN 0 ELSE 1 END, p.created_at DESC LIMIT 1",
                (shop_id, order_id),
            ).fetchone()
            if not payment:
                raise ValueError("This order has no verified payment available to refund.")
            if payment["provider"] == "razorpay" and not _provider_id(payment["provider_payment_id"], "pay_"):
                raise ValueError("The verified online transaction reference is missing.")
            if payment["provider"] == "razorpay" and amount_paise < 100:
                raise ValueError("Razorpay refunds must be at least ₹1.00.")
            reserved = conn.execute(
                "SELECT coalesce(sum(amount_paise),0) FROM refunds WHERE shop_id = ? AND payment_id = ? "
                "AND status NOT IN ('failed','rejected')", (shop_id, payment["id"]),
            ).fetchone()[0]
            if amount_paise > payment["amount_paise"] - reserved:
                raise ValueError("Refund amount exceeds the remaining refundable balance.")
            refund_id = str(uuid.uuid4())
            timestamp = now_iso()
            status = "processed" if payment["provider"] == "counter" else "processing"
            conn.execute(
                "INSERT INTO refunds(id, shop_id, payment_id, amount_paise, provider_refund_id, status, "
                "created_at, idempotency_key, reason, processed_at) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                (refund_id, shop_id, payment["id"], amount_paise, status, timestamp, idempotency_key, reason,
                 timestamp if status == "processed" else None),
            )
            log_action(conn, shop_id, actor_id, "refund.counter_recorded" if payment["provider"] == "counter" else "refund.requested",
                       "refund", refund_id, {"amount_paise": amount_paise, "reason": reason})
            refund = dict(conn.execute("SELECT * FROM refunds WHERE id = ?", (refund_id,)).fetchone())
            if payment["provider"] == "counter":
                _refresh_refund_total(conn, payment["id"])
                invalidate_shop(shop_id)
        if payment["provider"] == "counter" or refund["status"] != "processing" or refund["provider_refund_id"]:
            return refund
    # The provider key is unique across our whole installation, not just one
    # shop. The saved reservation keeps the same body/key if a response is lost.
    remote = _razorpay_request(
        "POST", f"/payments/{payment['provider_payment_id']}/refund",
        {"amount": amount_paise, "receipt": refund["id"].replace("-", ""),
         "notes": {"shop_refund_id": refund["id"], "reason": reason}},
        {"X-Refund-Idempotency": refund["id"]},
    )
    if remote.get("amount") != amount_paise or not _provider_id(remote.get("id"), "rfnd_") \
            or remote.get("payment_id", payment["provider_payment_id"]) != payment["provider_payment_id"]:
        raise PaymentGatewayError("The payment provider refund response did not match the requested amount.")
    if remote.get("status") not in ("processed", "pending", "failed"):
        raise PaymentGatewayError("The payment provider has not confirmed the refund status.")
    with atomic(conn):
        prior = conn.execute("SELECT * FROM refunds WHERE id = ? AND shop_id = ?", (refund["id"], shop_id)).fetchone()
        if prior["provider_refund_id"] and prior["provider_refund_id"] != remote["id"]:
            raise PaymentGatewayError("The payment provider returned a different refund reference. Review the existing refund.")
        if conn.execute("SELECT 1 FROM refunds WHERE provider_refund_id = ? AND id != ?", (remote["id"], refund["id"])).fetchone():
            raise PaymentGatewayError("This provider refund reference already belongs to another request. Reconcile it before retrying.")
        if prior["status"] not in ("processed", "completed") and not (
                prior["status"] == "failed" and remote["status"] == "pending"):
            conn.execute("UPDATE refunds SET provider_refund_id = ?, status = ?, processed_at = coalesce(processed_at, ?) "
                         "WHERE id = ? AND shop_id = ?", (remote["id"], remote["status"],
                          now_iso() if remote["status"] == "processed" else None, refund["id"], shop_id))
        _refresh_refund_total(conn, payment["id"])
        invalidate_shop(shop_id)
        return dict(conn.execute("SELECT * FROM refunds WHERE id = ? AND shop_id = ?",
                                 (refund["id"], shop_id)).fetchone())
