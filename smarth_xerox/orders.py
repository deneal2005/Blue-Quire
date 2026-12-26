from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from . import config
from .accounts import notify, shop_settings
from .db import atomic_operation, now_iso
from .pricing import quote_order, selected_page_count
from .security import digest, random_token

DEFAULT_ORDER_STATUS = "awaiting_payment"


class QuoteChangedError(ValueError):
    """Customer must review the current quote before checkout."""


@atomic_operation
def create_draft(conn, shop_id: str, idempotency_key: str) -> tuple[dict, str]:
    existing = conn.execute(
        "SELECT id, token_hash, expires_at FROM drafts WHERE shop_id = ? AND idempotency_key = ?",
        (shop_id, idempotency_key),
    ).fetchone()
    if existing:
        raise ValueError("This upload session already exists. Reload the page to start a fresh order.")
    draft_id, token = str(uuid.uuid4()), random_token(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO drafts(id, token_hash, shop_id, idempotency_key, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (draft_id, digest(token), shop_id, idempotency_key, expires, now_iso()),
    )
    return {"id": draft_id, "expires_at": expires}, token


def find_draft(conn, shop_id: str, token: str) -> dict | None:
    row = conn.execute(
        "SELECT id, shop_id, token_hash FROM drafts WHERE shop_id = ? AND token_hash = ? AND expires_at > ?",
        (shop_id, digest(token), now_iso()),
    ).fetchone()
    return dict(row) if row else None


def draft_documents(conn, shop_id: str, draft_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, original_name, size_bytes, page_count, needs_review, settings_json FROM documents "
        "WHERE shop_id = ? AND draft_id = ? AND order_id IS NULL ORDER BY created_at, id",
        (shop_id, draft_id),
    )
    return [{**dict(row), "settings": json.loads(row["settings_json"])} for row in rows]


@atomic_operation
def update_document_settings(conn, shop_id: str, draft_id: str, document_id: str, settings: dict,
                              shop_config: dict) -> dict:
    allowed = {"color", "sides", "paper_size", "copies", "page_selection", "add_ons", "orientation", "instructions", "pages_per_sheet", "margin_mm", "gap_mm"}
    if not isinstance(settings, dict) or set(settings) - allowed:
        raise ValueError("The document settings contain unsupported fields.")
    row = conn.execute(
        "SELECT d.id, d.settings_json, d.page_count FROM documents d JOIN drafts dr ON dr.id = d.draft_id "
        "AND dr.shop_id = d.shop_id WHERE d.shop_id = ? AND d.draft_id = ? AND d.id = ? "
        "AND d.order_id IS NULL AND dr.expires_at > ? AND NOT EXISTS "
        "(SELECT 1 FROM orders o WHERE o.shop_id = dr.shop_id AND o.tracking_token_hash = dr.token_hash)",
        (shop_id, draft_id, document_id, now_iso()),
    ).fetchone()
    if not row:
        raise ValueError("Document not found in this active upload session.")
    updated = {"pages_per_sheet": 1, **json.loads(row["settings_json"]), **settings}
    _validate_settings(updated, row["page_count"], shop_config)
    updated["add_ons"] = sorted(set(updated.get("add_ons", [])))
    if updated.get("page_selection", "").strip().lower() in ("all", ""):
        updated["page_selection"] = "all"
    else:
        updated["page_selection"] = updated["page_selection"].replace(" ", "")
    conn.execute("UPDATE documents SET settings_json = ? WHERE shop_id = ? AND id = ? AND draft_id = ? AND order_id IS NULL",
                 (json.dumps(updated, separators=(",", ":")), shop_id, document_id, draft_id))
    return updated


def _validate_settings(settings: dict, pages: int | None, shop_config: dict) -> None:
    if settings.get("color", "bw") not in ("bw", "color") or settings.get("sides", "single") not in ("single", "double"):
        raise ValueError("Choose supported print settings.")
    if settings.get("paper_size", "A4") not in shop_config["general"].get("enabled_paper_sizes", ["A4"]):
        raise ValueError("This paper size is not enabled by the shop.")
    copies = settings.get("copies", 1)
    maximum = shop_config["printing"].get("max_copies", 20)
    if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= maximum:
        raise ValueError(f"Copies must be between 1 and {maximum}.")
    add_ons = settings.get("add_ons", [])
    enabled = set(shop_config["general"].get("enabled_add_ons", []))
    if not isinstance(add_ons, list) or any(not isinstance(item, str) or item not in enabled for item in add_ons):
        raise ValueError("A selected additional service is not offered by the shop.")
    instructions = settings.get("instructions", "")
    if not isinstance(instructions, str) or len(instructions) > 500:
        raise ValueError("Custom instructions must be text of 500 characters or fewer.")
    if settings.get("orientation", "auto") not in ("auto", "portrait", "landscape"):
        raise ValueError("Choose a supported print orientation.")
    from .layout import validate_layout
    validate_layout(settings)
    selected_page_count(settings.get("page_selection", "all"), pages)


def _quote_with_revision(shop_config: dict, documents: list[dict]) -> dict:
    quote = quote_order(shop_config["pricing"], documents)
    revision = hashlib.sha256(json.dumps({"pricing": shop_config["pricing"], "documents": documents,
                                         "quote": quote}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {**quote, "quote_revision": revision}


def quote_draft(conn, shop_id: str, draft_id: str, shop_config: dict) -> dict:
    return _quote_with_revision(shop_config, draft_documents(conn, shop_id, draft_id))


def _check_upi(payment_method: str, shop_config: dict, quote: dict) -> None:
    if payment_method != "upi":
        return
    if not shop_config["general"].get("upi_id"):
        raise ValueError("UPI payment is not enabled by this shop.")
    if quote["total_paise"] < 100:
        raise ValueError("UPI payment requires an order total of at least ₹1.00.")


def _expect_payment(conn, shop_id: str, order_id: str, amount_paise: int, timestamp: str) -> None:
    """A pending receipt that shop staff confirm once the cash or UPI money has arrived."""
    conn.execute(
        "INSERT INTO payments(id, shop_id, order_id, provider, amount_paise, status, idempotency_key, created_at, updated_at) "
        "VALUES (?, ?, ?, 'counter', ?, 'pending', ?, ?, ?)",
        (str(uuid.uuid4()), shop_id, order_id, amount_paise, f"counter:{order_id}", timestamp, timestamp))


def _ticket(conn, shop_id: str) -> str:
    year = datetime.now(timezone.utc).year
    row = conn.execute(
        "INSERT INTO ticket_counters(shop_id, year, next_number) VALUES (?, ?, 2) "
        "ON CONFLICT(shop_id, year) DO UPDATE SET next_number=ticket_counters.next_number+1 RETURNING next_number - 1 AS number",
        (shop_id, year),
    ).fetchone()
    return f"XRX-{year}-{row['number']:05d}"


@atomic_operation
def create_order(conn, shop: dict, draft: dict, draft_token: str, customer_name: str,
                 customer_phone: str, payment_method: str, idempotency_key: str,
                 shop_config: dict, accepted_total_paise: int | None = None,
                 quote_revision: str | None = None) -> tuple[dict, str, bool]:
    if not isinstance(draft, dict) or draft.get("shop_id") != shop["id"] or not isinstance(draft_token, str) \
            or not draft_token or draft.get("token_hash") != digest(draft_token):
        raise ValueError("This upload session does not match the order request.")
    request_payload = {
        "draft_id": draft["id"], "customer_name": customer_name.strip(),
        "customer_phone": customer_phone.strip(), "payment_method": payment_method,
    }
    if quote_revision is not None:
        request_payload["quote_revision"] = quote_revision
    if accepted_total_paise is not None:
        request_payload["accepted_total_paise"] = accepted_total_paise
    request_hash = hashlib.sha256(json.dumps(request_payload, sort_keys=True).encode()).hexdigest()
    prior = conn.execute(
        "SELECT id, request_hash, tracking_token_hash, source_draft_id, ticket, status, payment_status, total_paise, "
        "payment_method, created_at, pricing_snapshot_json FROM orders WHERE shop_id = ? AND idempotency_key = ?",
        (shop["id"], idempotency_key),
    ).fetchone()
    if prior:
        if prior["request_hash"] != request_hash or prior["tracking_token_hash"] != digest(draft_token) \
                or prior["source_draft_id"] not in (None, draft["id"]):
            raise ValueError("This order request key was already used with different details.")
        replay = {key: prior[key] for key in ("id", "ticket", "status", "payment_status", "total_paise",
                                               "payment_method", "created_at")}
        snapshot = json.loads(prior["pricing_snapshot_json"])
        replay.update(items=snapshot["items"], needs_review=bool(snapshot.get("needs_review", False)))
        return replay, draft_token, True
    if not conn.execute("SELECT 1 FROM shops WHERE id = ? AND status = 'active'", (shop["id"],)).fetchone():
        raise ValueError("This shop is not accepting orders right now.")
    if not conn.execute("SELECT 1 FROM drafts WHERE id = ? AND shop_id = ? AND token_hash = ? AND expires_at > ?",
                        (draft["id"], shop["id"], digest(draft_token), now_iso())).fetchone():
        raise ValueError("This upload session expired. Start a new order.")
    if conn.execute("SELECT 1 FROM orders WHERE shop_id = ? AND tracking_token_hash = ?",
                    (shop["id"], digest(draft_token))).fetchone():
        raise ValueError("This upload session was already submitted. Start a new order.")
    # A quote revision represents the real shop settings read inside the
    # transaction, not a stale pre-checkout copy. Legacy direct dev callers
    # may still supply test-specific settings.
    if quote_revision is not None or config.is_public():
        shop_config = shop_settings(conn, shop["id"])
    profile = shop_config["profile"]
    if not profile.get("service_available", True):
        raise ValueError("This shop is currently unavailable for orders.")
    documents = draft_documents(conn, shop["id"], draft["id"])
    if not documents:
        raise ValueError("Add at least one document before placing an order.")
    if len(documents) > shop_config["general"].get("max_files", 10):
        raise ValueError("This order has more files than the shop allows.")
    for document in documents:
        _validate_settings(document["settings"], document["page_count"], shop_config)
    quote = _quote_with_revision(shop_config, documents)
    if quote_revision is not None or config.is_public():
        if quote_revision != quote["quote_revision"]:
            raise QuoteChangedError("Your quote changed or expired. Refresh your quote and review it before placing the order.")
        if not quote["needs_review"] or accepted_total_paise is not None:
            if isinstance(accepted_total_paise, bool) or not isinstance(accepted_total_paise, int) or accepted_total_paise != quote["total_paise"]:
                raise QuoteChangedError("Your quote total changed. Refresh your quote and confirm the new total before placing the order.")
    elif accepted_total_paise is not None and (isinstance(accepted_total_paise, bool) or not isinstance(accepted_total_paise, int)
                                                 or accepted_total_paise != quote["total_paise"]):
        raise QuoteChangedError("Your quote total changed. Refresh your quote and confirm the new total before placing the order.")
    if quote["needs_review"]:
        if payment_method != "review":
            raise ValueError("A document page count needs shop verification. Request a price review before choosing payment.")
    else:
        if payment_method not in ("counter", "upi", "razorpay"):
            raise ValueError("Choose an available payment method.")
        _check_upi(payment_method, shop_config, quote)
        if payment_method == "counter" and not shop_config["general"].get("cash_allowed", False):
            raise ValueError("Counter payment is not enabled by this shop.")
        if payment_method == "razorpay":
            slug = conn.execute("SELECT slug FROM shops WHERE id = ?", (shop["id"],)).fetchone()["slug"]
            if not config.online_checkout_allowed(slug):
                raise ValueError("Online payment is not enabled for this shop.")
            if quote["total_paise"] < 100:
                raise ValueError("Online payment requires an order total of at least ₹1.00.")
    order_id, ticket, timestamp = str(uuid.uuid4()), _ticket(conn, shop["id"]), now_iso()
    start_status = "payment_verification" if quote["needs_review"] else "awaiting_payment"
    conn.execute(
        "INSERT INTO orders(id, shop_id, ticket, tracking_token_hash, customer_name, customer_phone, status, "
        "payment_status, payment_method, subtotal_paise, tax_paise, total_paise, pricing_snapshot_json, "
        "idempotency_key, request_hash, created_at, updated_at, source_draft_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (order_id, shop["id"], ticket, draft["token_hash"], customer_name.strip() or None,
         customer_phone.strip() or None, start_status, payment_method, quote["subtotal_paise"],
         quote["tax_paise"], quote["total_paise"], json.dumps(quote, separators=(",", ":")),
         idempotency_key, request_hash, timestamp, timestamp, draft["id"]),
    )
    conn.execute("UPDATE documents SET order_id = ?, draft_id = NULL WHERE shop_id = ? AND draft_id = ?",
                 (order_id, shop["id"], draft["id"]))
    if payment_method in ("counter", "upi"):
        _expect_payment(conn, shop["id"], order_id, quote["total_paise"], timestamp)
    notify(conn, shop["id"], "owner", "New print order",
           f"{ticket} needs page-count review before its final price and payment can be confirmed." if quote["needs_review"]
           else f"{ticket} is waiting for payment verification.", order_id)
    return {
        "id": order_id, "ticket": ticket, "status": start_status, "payment_status": "pending",
        "total_paise": quote["total_paise"], "payment_method": payment_method,
        "items": quote["items"], "needs_review": quote["needs_review"], "created_at": timestamp,
    }, draft_token, False


@atomic_operation
def finalize_page_count_review(conn, shop_id: str, order_id: str, page_counts: dict,
                               payment_method: str, shop_config: dict, actor_id: str) -> dict:
    if not isinstance(page_counts, dict):
        raise ValueError("Page counts must be provided for every document awaiting review.")
    order = conn.execute("SELECT * FROM orders WHERE shop_id = ? AND id = ?", (shop_id, order_id)).fetchone()
    if not order:
        raise ValueError("Order not found.")
    if order["status"] != "payment_verification" or order["payment_status"] != "pending":
        raise ValueError("This order is not waiting for page-count review.")
    unknown = conn.execute("SELECT id FROM documents WHERE shop_id = ? AND order_id = ? AND needs_review = 1",
                           (shop_id, order_id)).fetchall()
    expected = {row["id"] for row in unknown}
    if not expected or set(page_counts) != expected:
        raise ValueError("Enter a verified page count for each document awaiting review.")
    max_pages = shop_config["general"].get("max_pages", 1000)
    for document_id in expected:
        pages = page_counts[document_id]
        if isinstance(pages, bool) or not isinstance(pages, int) or not 1 <= pages <= max_pages:
            raise ValueError(f"Page counts must be whole numbers between 1 and {max_pages}.")
        conn.execute("UPDATE documents SET page_count = ?, needs_review = 0 WHERE shop_id = ? AND order_id = ? AND id = ?",
                     (pages, shop_id, order_id, document_id))
    if payment_method not in ("counter", "upi", "razorpay"):
        raise ValueError("Choose how the customer will pay after the price is confirmed.")
    if payment_method == "counter" and not shop_config["general"].get("cash_allowed", False):
        raise ValueError("Counter payment is disabled for this shop.")
    if payment_method == "razorpay":
        shop = conn.execute("SELECT slug FROM shops WHERE id = ? AND status = 'active'", (shop_id,)).fetchone()
        if not shop or not config.online_checkout_allowed(shop["slug"]):
            raise ValueError("Online payment is not enabled for this shop.")
    documents = []
    for row in conn.execute("SELECT id, original_name, page_count, settings_json FROM documents "
                             "WHERE shop_id = ? AND order_id = ? ORDER BY created_at, id", (shop_id, order_id)):
        documents.append({**dict(row), "settings": json.loads(row["settings_json"])})
    for document in documents:
        _validate_settings(document["settings"], document["page_count"], shop_config)
    quote = quote_order(shop_config["pricing"], documents)
    if quote["needs_review"]:
        raise ValueError("One or more page counts still need review.")
    _check_upi(payment_method, shop_config, quote)
    if payment_method == "razorpay" and quote["total_paise"] < 100:
        raise ValueError("Online payment requires an order total of at least ₹1.00.")
    timestamp = now_iso()
    conn.execute("UPDATE orders SET status = 'awaiting_payment', payment_method = ?, subtotal_paise = ?, tax_paise = ?, "
                 "total_paise = ?, pricing_snapshot_json = ?, updated_at = ? WHERE shop_id = ? AND id = ?",
                 (payment_method, quote["subtotal_paise"], quote["tax_paise"], quote["total_paise"],
                  json.dumps(quote, separators=(",", ":")), timestamp, shop_id, order_id))
    if payment_method in ("counter", "upi"):
        _expect_payment(conn, shop_id, order_id, quote["total_paise"], timestamp)
    from .accounts import log_action
    log_action(conn, shop_id, actor_id, "order.page_count_reviewed", "order", order_id,
               {"page_counts": page_counts, "payment_method": payment_method, "total_paise": quote["total_paise"]})
    notify(conn, shop_id, "customer", "Price confirmed",
           f"The shop confirmed your document pages. The order total is ₹{quote['total_paise'] / 100:.2f}. "
           + ("Pay at the counter when you arrive." if payment_method == "counter"
              else "Pay by UPI from this page." if payment_method == "upi" else "Open your tracking page to pay online."), order_id)
    notify(conn, shop_id, "owner", "Price confirmed", f"{order['ticket']} is ready for payment.", order_id)
    return {"id": order_id, "ticket": order["ticket"], "status": "awaiting_payment",
            "payment_method": payment_method, "payment_status": "pending", "total_paise": quote["total_paise"],
            "quote": quote}


def tracking_order(conn, shop_id: str, ticket: str, tracking_token: str) -> dict | None:
    row = conn.execute(
        "SELECT id, ticket, customer_name, status, payment_status, payment_method, total_paise, created_at, updated_at, "
        "(SELECT n.message FROM notifications n WHERE n.shop_id = orders.shop_id AND n.order_id = orders.id "
        "AND n.audience = 'customer' ORDER BY n.created_at DESC LIMIT 1) AS customer_notice, "
        "(SELECT p.claimed_at FROM payments p WHERE p.shop_id = orders.shop_id AND p.order_id = orders.id "
        "AND p.claimed_at IS NOT NULL LIMIT 1) AS payment_claimed_at, "
        "(SELECT p.customer_reference FROM payments p WHERE p.shop_id = orders.shop_id AND p.order_id = orders.id "
        "ORDER BY p.created_at DESC LIMIT 1) AS payment_reference, "
        "(SELECT p.verification_note FROM payments p WHERE p.shop_id = orders.shop_id AND p.order_id = orders.id "
        "AND p.status = 'pending' ORDER BY p.created_at DESC LIMIT 1) AS payment_verification_note "
        "FROM orders WHERE shop_id = ? AND ticket = ? AND tracking_token_hash = ?",
        (shop_id, ticket, hashlib.sha256(tracking_token.encode()).hexdigest()),
    ).fetchone()
    if not row:
        return None
    order = dict(row)
    # Return only the finishing quantity, not document names or file metadata.
    settings_rows = conn.execute("SELECT settings_json FROM documents WHERE shop_id = ? AND order_id = ?",
                                 (shop_id, order["id"])).fetchall()
    order["binding_copies"] = sum(
        settings.get("copies", 1) for settings in (json.loads(doc["settings_json"]) for doc in settings_rows)
        if "binding" in settings.get("add_ons", [])
    )
    order["can_cancel"] = _customer_can_cancel(conn, shop_id, order)
    return order


def _customer_can_cancel(conn, shop_id: str, order: dict) -> bool:
    """Only before any money could have moved. After that the shop has to settle it."""
    return (order["status"] in ("payment_verification", "awaiting_payment") and order["payment_status"] == "pending"
            and not conn.execute("SELECT 1 FROM payments WHERE shop_id = ? AND order_id = ? AND "
                                 "(provider != 'counter' OR status != 'pending' OR claimed_at IS NOT NULL)", (shop_id, order["id"])).fetchone())


@atomic_operation
def cancel_by_customer(conn, shop_id: str, ticket: str, tracking_token: str) -> bool:
    order = tracking_order(conn, shop_id, ticket, tracking_token)
    if not order:
        return False
    if order["status"] == "cancelled":
        return True
    if not order["can_cancel"]:
        raise ValueError("This order can no longer be cancelled here. Please ask the shop.")
    conn.execute("UPDATE orders SET status = 'cancelled', updated_at = ? WHERE shop_id = ? AND id = ?",
                 (now_iso(), shop_id, order["id"]))
    from .accounts import log_action
    log_action(conn, shop_id, None, "order.cancelled_by_customer", "order", order["id"])
    notify(conn, shop_id, "owner", "Order cancelled", f"{order['ticket']} was cancelled by the customer before payment.", order["id"])
    return True
