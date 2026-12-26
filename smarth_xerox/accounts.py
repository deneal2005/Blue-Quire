from __future__ import annotations

import json
import re
import sqlite3
import uuid

from .db import now_iso
from .security import DUMMY_PASSWORD_HASH, password_hash, verify_password

DEFAULT_SETTINGS = {
    "profile": {
        "address": "", "phone": "", "email": "", "instructions": "",
        "availability": "open", "service_available": True, "estimated_minutes": None,
    },
    "pricing": {
        "rates": {}, "minimum_order_paise": 0, "service_fee_paise": 0,
        "tax_rate_bps": 0, "discount_rate_bps": 0,
        "binding_per_copy_paise": 0, "stapling_per_copy_paise": 0,
    },
    "general": {
        "max_file_bytes": 30 * 1024 * 1024, "max_files": 10, "max_pages": 1000,
        "retention_days": 7, "currency": "INR", "timezone": "Asia/Kolkata",
        "cash_allowed": True, "upi_id": "", "require_upi_reference": False,
        "upi_webhook_secret": "",
        "geofence_enabled": False, "geofence_radius_meters": 100,
        "shop_latitude": None, "shop_longitude": None,
        "formats": ["pdf", "jpg", "jpeg", "png"],
        "enabled_paper_sizes": ["A4"], "enabled_add_ons": [],
    },
    "printing": {
        "mode": "manual", "automatic_enabled": False, "manual_approval": True,
        "approve_color": True, "approve_large_jobs": True, "large_job_pages": 100,
        "max_pages_per_job": 200, "max_copies": 20, "retry_limit": 2,
        "default_printer": "", "color_printer": "",
        "auto_select_by_driver": True,
        "auto_retry_on_error": True,
        "fallback_to_color_on_bw_outage": False,
        "auto_complete_unattended": False,
        "printers": [],
    },
}

PERMISSION_NAMES = (
    "orders.view", "orders.download", "orders.manage", "printing.approve",
    "payments.manage", "reports.view", "prices.manage", "settings.manage", "staff.manage",
)


def normalized_email(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Enter a valid email address.")
    clean = value.strip().lower()
    if (not 3 <= len(clean) <= 254
            or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", clean)
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in clean)):
        raise ValueError("Enter a valid email address.")
    # An unpaired Unicode surrogate is rejected before touching SQLite or logging.
    clean.encode("utf-8")
    return clean


def _shop_identity(name, slug, email, owner_name, address, phone) -> tuple[str, ...]:
    if not isinstance(slug, str):
        raise ValueError("Shop URL must use lowercase letters, numbers, and hyphens.")
    clean_slug = slug.strip().lower()
    if len(clean_slug) > 60 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", clean_slug):
        raise ValueError("Shop URL must use lowercase letters, numbers, and hyphens.")
    clean_email = normalized_email(email)
    values = []
    for text, label, maximum, required in (
        (name, "Shop name", 120, True), (owner_name, "Owner name", 120, False),
        (address, "Address", 500, False), (phone, "Phone", 32, False),
    ):
        if not isinstance(text, str) or len(text.strip()) > maximum or (required and not text.strip()):
            raise ValueError(f"{label} must contain at most {maximum} characters.")
        cleaned = text.strip()
        cleaned.encode("utf-8")
        values.append(cleaned)
    return values[0], clean_slug, clean_email, values[1], values[2], values[3]


def log_action(conn: sqlite3.Connection, shop_id: str | None, actor_id: str | None,
               action: str, entity_type: str, entity_id: str | None = None, details: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log(id, shop_id, actor_id, action, entity_type, entity_id, details_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), shop_id, actor_id, action, entity_type, entity_id,
         json.dumps(details or {}, separators=(",", ":")), now_iso()),
    )


def notify(conn: sqlite3.Connection, shop_id: str, audience: str, title: str,
           message: str, order_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO notifications(id, shop_id, order_id, audience, title, message, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), shop_id, order_id, audience, title[:100], message[:500], now_iso()),
    )


def setup_shop(conn: sqlite3.Connection, name: str, slug: str, email: str, password: str,
               owner_name: str = "Shop owner", address: str = "", phone: str = "") -> tuple[str, str]:
    if conn.execute("SELECT 1 FROM shops LIMIT 1").fetchone():
        raise ValueError("A shop is already configured. Use the owner dashboard to manage it.")
    return create_shop(conn, name, slug, email, password, owner_name, address, phone, action="shop.initialized")


def create_shop(conn: sqlite3.Connection, name: str, slug: str, email: str, password: str | None,
                owner_name: str, address: str = "", phone: str = "", *, approved: bool = True,
                verifier: str | None = None, action: str = "shop.created") -> tuple[str, str]:
    """Create a shop and its owner. A caller that already hashed the password passes the verifier."""
    from .billing import start_trial
    from .cache import invalidate_platform, invalidate_shop
    name, clean_slug, clean_email, owner_name, address, phone = _shop_identity(
        name, slug, email, owner_name, address, phone)
    shop_id, user_id, timestamp = str(uuid.uuid4()), str(uuid.uuid4()), now_iso()
    profile = {**DEFAULT_SETTINGS["profile"], "address": address, "phone": phone, "email": clean_email}
    conn.execute("INSERT INTO shops(id, slug, name, created_at, approved_at) VALUES (?, ?, ?, ?, ?)",
                 (shop_id, clean_slug, name, timestamp, timestamp if approved else None))
    conn.execute("INSERT INTO users(id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                 (user_id, clean_email, owner_name or "Shop owner", verifier or password_hash(password), timestamp))
    conn.execute("INSERT INTO shop_members(shop_id, user_id, role, created_at) VALUES (?, ?, 'owner', ?)",
                 (shop_id, user_id, timestamp))
    for key, value in DEFAULT_SETTINGS.items():
        initial = profile if key == "profile" else value
        conn.execute("INSERT INTO shop_settings(shop_id, setting_key, value_json, updated_by, updated_at) VALUES (?, ?, ?, ?, ?)",
                     (shop_id, key, json.dumps(initial, separators=(",", ":")), user_id, timestamp))
    start_trial(conn, shop_id)
    log_action(conn, shop_id, None if action == "shop.created" else user_id, action, "shop", shop_id)
    invalidate_shop(shop_id, clean_slug)
    invalidate_platform()
    return shop_id, user_id


def create_super_admin(conn: sqlite3.Connection, email: str, name: str, password: str) -> str:
    clean_email = normalized_email(email)
    if not isinstance(name, str) or len(name.strip()) > 120:
        raise ValueError("Admin name must contain at most 120 characters.")
    user_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO users(id, email, name, password_hash, global_role, created_at) VALUES (?, ?, ?, ?, 'super_admin', ?)",
        (user_id, clean_email, name.strip() or "Platform admin", password_hash(password), now_iso()),
    )
    log_action(conn, None, user_id, "admin.created", "user", user_id)
    return user_id


def authenticate(conn: sqlite3.Connection, email: str, password: str) -> dict | None:
    try:
        clean_email = normalized_email(email)
    except (ValueError, UnicodeError):
        clean_email = ""
    user = conn.execute("SELECT * FROM users WHERE email = ? COLLATE NOCASE", (clean_email,)).fetchone()
    password_verifier = (user["password_hash"] if user and not user["disabled"] else DUMMY_PASSWORD_HASH)
    valid = verify_password(password, password_verifier)
    if not user or user["disabled"] or not valid:
        return None
    return dict(user)


def membership(conn: sqlite3.Connection, user_id: str, shop_id: str) -> dict | None:
    row = conn.execute(
        "SELECT role, permissions_json, is_active FROM shop_members WHERE shop_id = ? AND user_id = ?",
        (shop_id, user_id),
    ).fetchone()
    if not row or not row["is_active"]:
        return None
    try:
        permissions = json.loads(row["permissions_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        permissions = {}
    return {"role": row["role"], "permissions": permissions if isinstance(permissions, dict) else {},
            "is_active": bool(row["is_active"])}


def shop_settings(conn: sqlite3.Connection, shop_id: str) -> dict:
    from .cache import CACHE
    from .db import db_cache_stamp
    ver = CACHE.version(f"shop:{shop_id}")
    cache_key = f"shop_settings:{shop_id}:v{ver}:{db_cache_stamp(conn)}"
    cached = CACHE.get_json(cache_key)
    if cached is not None:
        return cached
    result = json.loads(json.dumps(DEFAULT_SETTINGS))
    rows = conn.execute("SELECT setting_key, value_json FROM shop_settings WHERE shop_id = ?", (shop_id,))
    for row in rows:
        key = row["setting_key"]
        if key in result:
            loaded = json.loads(row["value_json"])
            if isinstance(result[key], dict) and isinstance(loaded, dict):
                result[key] = {**result[key], **loaded}
            else:
                result[key] = loaded
    CACHE.set_json(cache_key, result, ttl_seconds=60)
    return result


def save_setting(conn: sqlite3.Connection, shop_id: str, key: str, value: dict,
                 actor_id: str, allowed_keys: tuple[str, ...]) -> None:
    from .cache import invalidate_shop
    if key not in allowed_keys:
        raise ValueError("This setting cannot be changed here.")
    if not isinstance(value, dict):
        raise ValueError("Settings must be sent as an object.")
    if key == "pricing":
        conn.execute(
            "INSERT INTO pricing_history(id, shop_id, actor_id, snapshot_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), shop_id, actor_id, json.dumps(value, separators=(",", ":")), now_iso()),
        )
    conn.execute(
        "INSERT INTO shop_settings(shop_id, setting_key, value_json, updated_by, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(shop_id, setting_key) DO UPDATE SET value_json=excluded.value_json, "
        "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        (shop_id, key, json.dumps(value, separators=(",", ":")), actor_id, now_iso()),
    )
    log_action(conn, shop_id, actor_id, f"settings.{key}.updated", "shop_setting", key)
    invalidate_shop(shop_id)
