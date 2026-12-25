"""Shop sign-up, password reset links and two-step sign-in (TOTP, RFC 6238)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from . import qrcode
from .accounts import create_shop, log_action, normalized_email, notify
from .billing import rules, start_trial
from .db import atomic_operation, now_iso
from .security import digest, random_token, safe_equal

RESET_HOURS = 24
MAX_WAITING_SHOPS = 200
STEP_SECONDS = 30


# ---------- Sign-up and approval ----------

def _free_slug(conn, name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:40].strip("-") or "print-shop"
    slug, number = base, 1
    while conn.execute("SELECT 1 FROM shops WHERE slug = ?", (slug,)).fetchone():
        number += 1
        slug = f"{base}-{number}" if number < 20 else f"{base}-{secrets.token_hex(4)}"
    return slug


def check_sign_up(conn, payload: dict) -> dict:
    """Validate before the slow password hash is computed."""
    if not rules(conn)["signups_open"]:
        raise ValueError("New shops cannot sign up right now. Please contact Blue Quire support.")
    details = {}
    for key, label, limit in (("shop_name", "your shop name", 120), ("owner_name", "your name", 120),
                              ("address", "your shop address", 500)):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
            raise ValueError(f"Enter {label}.")
        details[key] = value.strip()
    phone = re.sub(r"[\s()-]", "", payload["phone"]) if isinstance(payload.get("phone"), str) else ""
    if not re.fullmatch(r"(?:\+?91|0)?[6-9][0-9]{9}", phone):
        raise ValueError("Enter a 10-digit Indian mobile number.")
    details["phone"] = phone[-10:]
    details["email"] = normalized_email(payload.get("email"))
    password = payload.get("password")
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("Choose a password of at least 12 characters.")
    if payload.get("accept_terms") is not True:
        raise ValueError("Accept the terms of service to continue.")
    if conn.execute("SELECT 1 FROM users WHERE email = ? COLLATE NOCASE", (details["email"],)).fetchone():
        raise ValueError("This email already has an account. Sign in instead.")
    waiting = conn.execute("SELECT count(*) FROM shops WHERE approved_at IS NULL AND status = 'active'").fetchone()[0]
    if waiting >= MAX_WAITING_SHOPS:
        raise ValueError("Many shops are waiting for approval. Please try again tomorrow.")
    return details


@atomic_operation
def sign_up(conn, details: dict, verifier: str) -> tuple[str, str]:
    return create_shop(conn, details["shop_name"], _free_slug(conn, details["shop_name"]), details["email"], None,
                       details["owner_name"], details["address"], details["phone"], approved=False, verifier=verifier)


@atomic_operation
def approve_shop(conn, shop_id: str, actor_id: str) -> bool:
    """Open the shop to customers. Its free month starts now, not while it waited."""
    from .cache import invalidate_platform, invalidate_shop
    row = conn.execute("SELECT slug FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not conn.execute("UPDATE shops SET approved_at = ? WHERE id = ? AND approved_at IS NULL AND status = 'active'",
                        (now_iso(), shop_id)).rowcount:
        return False
    start_trial(conn, shop_id)
    log_action(conn, shop_id, actor_id, "platform.shop_approved", "shop", shop_id)
    notify(conn, shop_id, "owner", "Your shop is approved", "Customers can order now. Put your QR poster on the counter.")
    invalidate_shop(shop_id, row["slug"] if row else None)
    invalidate_platform()
    return True


# ---------- Password reset links ----------

@atomic_operation
def create_reset_link(conn, user_id: str, actor_id: str, shop_id: str) -> tuple[str, str]:
    """A one-use link. Only people with an account in exactly this shop can be reset."""
    allowed = conn.execute(
        "SELECT 1 FROM users u JOIN shop_members m ON m.user_id = u.id WHERE u.id = ? AND m.shop_id = ? AND u.disabled = 0 "
        "AND u.global_role = 'shop_user' AND NOT EXISTS (SELECT 1 FROM shop_members x WHERE x.user_id = u.id AND x.shop_id != ?)",
        (user_id, shop_id, shop_id)).fetchone()
    if not allowed:
        raise ValueError("This account cannot be reset from here. Contact Blue Quire support.")
    token = random_token(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=RESET_HOURS)).isoformat(timespec="seconds")
    conn.execute("DELETE FROM password_resets WHERE user_id = ? OR expires_at <= ?", (user_id, now_iso()))
    conn.execute("INSERT INTO password_resets(token_hash, user_id, created_by, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
                 (digest(token), user_id, actor_id, expires, now_iso()))
    log_action(conn, shop_id, actor_id, "account.reset_link_created", "user", user_id)
    return token, expires


def reset_user(conn, token) -> str | None:
    if not isinstance(token, str) or not token.isascii() or not 32 <= len(token) <= 128:
        return None
    row = conn.execute("SELECT r.user_id FROM password_resets r JOIN users u ON u.id = r.user_id "
                       "WHERE r.token_hash = ? AND r.expires_at > ? AND u.disabled = 0", (digest(token), now_iso())).fetchone()
    return row["user_id"] if row else None


@atomic_operation
def finish_reset(conn, token: str, verifier: str) -> bool:
    user_id = reset_user(conn, token)
    if not user_id:
        return False
    # The usual reason to need a link is a lost phone, so two-step sign-in is
    # switched off too. The owner is asked to turn it on again.
    clear_two_step(conn, user_id)
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (verifier, user_id))
    conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    log_action(conn, None, user_id, "auth.password_reset", "user", user_id)
    return True


# ---------- Two-step sign-in ----------

def _code(secret: str, step: int) -> str:
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06}"


def _matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    current = int((time.time() if now is None else now) // STEP_SECONDS)
    # One step either side covers a phone clock that is slightly off.
    return next((step for step in (current, current - 1, current + 1) if safe_equal(_code(secret, step), code)), None)


def clear_two_step(conn, user_id: str) -> None:
    conn.execute("UPDATE users SET totp_secret = NULL, totp_enabled_at = NULL, totp_last_step = 0, recovery_codes_json = '[]' "
                 "WHERE id = ?", (user_id,))


@atomic_operation
def start_two_step(conn, user_id: str) -> dict:
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    if not conn.execute("UPDATE users SET totp_secret = ? WHERE id = ? AND totp_enabled_at IS NULL", (secret, user_id)).rowcount:
        raise ValueError("Two-step sign-in is already on.")
    uri = f"otpauth://totp/Blue%20Quire?secret={secret}&issuer=Blue%20Quire"
    image = qrcode.svg(uri, foreground="#000000", label="Two-step sign-in QR code")
    return {"secret": secret, "qr": "data:image/svg+xml;base64," + base64.b64encode(image.encode()).decode()}


@atomic_operation
def enable_two_step(conn, user_id: str, code) -> list[str]:
    user = conn.execute("SELECT totp_secret, totp_enabled_at FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user["totp_secret"] or user["totp_enabled_at"]:
        raise ValueError("Start two-step sign-in again.")
    step = _matching_step(user["totp_secret"], re.sub(r"\s", "", code)) if isinstance(code, str) else None
    if step is None:
        raise ValueError("That code did not match. Enter the newest 6-digit code from your app.")
    codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(8)]
    conn.execute("UPDATE users SET totp_enabled_at = ?, totp_last_step = ?, recovery_codes_json = ? WHERE id = ?",
                 (now_iso(), step, json.dumps([digest(item) for item in codes]), user_id))
    log_action(conn, None, user_id, "auth.two_step_enabled", "user", user_id)
    return codes


@atomic_operation
def use_second_step(conn, user_id: str, code) -> bool:
    """Accept a fresh app code or an unused recovery code, each only once."""
    user = conn.execute("SELECT totp_secret, totp_enabled_at, totp_last_step, recovery_codes_json FROM users WHERE id = ?",
                        (user_id,)).fetchone()
    if not user or not user["totp_enabled_at"] or not isinstance(code, str) or len(code) > 40:
        return False
    clean = re.sub(r"\s", "", code).lower()
    if re.fullmatch(r"[0-9]{6}", clean):
        step = _matching_step(user["totp_secret"], clean)
        if step is None or step <= user["totp_last_step"]:
            return False
        conn.execute("UPDATE users SET totp_last_step = ? WHERE id = ?", (step, user_id))
        return True
    if re.fullmatch(r"[0-9a-f]{6}-?[0-9a-f]{6}", clean):
        used = digest(clean if "-" in clean else f"{clean[:6]}-{clean[6:]}")
        codes = json.loads(user["recovery_codes_json"])
        if used in codes:
            codes.remove(used)
            conn.execute("UPDATE users SET recovery_codes_json = ? WHERE id = ?", (json.dumps(codes), user_id))
            log_action(conn, None, user_id, "auth.recovery_code_used", "user", user_id, {"left": len(codes)})
            return True
    return False
