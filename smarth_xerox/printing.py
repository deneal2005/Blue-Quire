from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone

from . import config
from .accounts import DEFAULT_SETTINGS, log_action, notify, save_setting, shop_settings
from .cache import CACHE, invalidate_shop
from .db import atomic_operation, db_cache_stamp, now_iso
from .pricing import selected_page_count
from .security import digest, random_token


ACTIVE_JOB_STATES = "('queued','paused','claimed','downloading','submitting','submitted','spooler_reported','printing')"
PRINTER_ROLES = ("bw", "color", "both")
SUPPORTED_PAPER_SIZES = ("A4", "A3", "LEGAL", "LETTER")
PRINTER_ISSUE_LABELS = {
    "out_of_paper": "out of paper (reload tray — auto-resumes)",
    "paper_jam": "paper jam",
    "door_open": "cover or door open",
    "toner_empty": "toner or ink empty",
    "bin_full": "output tray full",
    "paused": "queue paused",
    "offline": "offline or unplugged",
    "agent_offline": "agent PC offline",
    "unknown": "waiting for agent",
}


def printer_issue_label(status: str | None, detail: str | None = "") -> str:
    s = str(status or "offline").strip().lower()
    if detail and s in PRINTER_ISSUE_LABELS:
        return detail.strip()
    return PRINTER_ISSUE_LABELS.get(s, s.replace("_", " "))


def infer_recommended_role(name: str, driver_name: str = "", color: bool | None = None) -> str:
    if color is True:
        return "color"
    if color is False:
        return "bw"
    haystack = f"{name} {driver_name}".lower()
    if any(tok in haystack for tok in ("mono", "monochrome", "b&w", "black & white", "lbp2900", "lbp6030", "m1005", "hl-l23", "1020")):
        return "bw"
    if any(tok in haystack for tok in ("smart tank", "hp540", "hp 540", "color", "ink tank", "pixma g", "l3110", "ecotank")):
        return "color"
    return "both"


def _clean_text(value, label: str, max_len: int, *, required: bool = False) -> str:
    if value is None:
        if required:
            raise ValueError(f"{label} is required.")
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    cleaned = value.strip()
    if required and not cleaned:
        raise ValueError(f"{label} is required.")
    if len(cleaned) > max_len or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValueError(f"{label} must be {max_len} characters or fewer and contain no control characters.")
    return cleaned


def normalize_printer_profile(raw: dict, existing_id: str | None = None) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Printer profile must be an object.")
    name = _clean_text(raw.get("name"), "Printer queue name", 160, required=True)
    display_name = _clean_text(raw.get("display_name"), "Display name", 120) or name
    role = str(raw.get("role", "both")).strip().lower()
    if role not in PRINTER_ROLES:
        raise ValueError("Printer role must be 'bw', 'color', or 'both'.")
    raw_color = raw.get("color")
    if raw_color is not None and not isinstance(raw_color, bool):
        raise ValueError("Printer color capability must be true, false, or null.")
    color = raw_color
    if color is None and role == "color":
        color = True
    raw_duplex = raw.get("duplex")
    if raw_duplex is not None and not isinstance(raw_duplex, bool):
        raise ValueError("Printer duplex capability must be true, false, or null.")
    raw_sizes = raw.get("paper_sizes", [])
    if raw_sizes is None:
        raw_sizes = []
    if not isinstance(raw_sizes, list):
        raise ValueError("Printer paper sizes must be a list.")
    paper_sizes: list[str] = []
    for item in raw_sizes:
        norm = str(item).strip().upper()
        if norm not in SUPPORTED_PAPER_SIZES:
            raise ValueError("Supported printer paper sizes are A4, A3, LEGAL, and LETTER.")
        if norm not in paper_sizes:
            paper_sizes.append(norm)
    raw_id = existing_id or raw.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        pid = raw_id.strip()[:64]
        if not all(c.isalnum() or c in "-_" for c in pid):
            raise ValueError("Invalid printer identifier.")
    else:
        pid = uuid.uuid4().hex[:12]
    source = "driver" if raw.get("source") == "driver" else "manual"
    return {
        "id": pid,
        "name": name,
        "display_name": display_name,
        "role": role,
        "color": color,
        "duplex": raw_duplex,
        "paper_sizes": paper_sizes,
        "is_default": bool(raw.get("is_default", False)),
        "enabled": bool(raw.get("enabled", True)),
        "driver_name": _clean_text(raw.get("driver_name"), "Driver name", 120),
        "notes": _clean_text(raw.get("notes"), "Notes", 200),
        "source": source,
    }


def normalize_printer_profiles(items) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError("Configured printers must be a list of at most 50 printers.")
    seen_names: set[str] = set()
    seen_ids: set[str] = set()
    normalized = []
    for raw in items:
        profile = normalize_printer_profile(raw)
        key = profile["name"].lower()
        if key in seen_names:
            raise ValueError(f"Duplicate printer name: {profile['name']}")
        if profile["id"] in seen_ids:
            profile["id"] = uuid.uuid4().hex[:12]
        seen_names.add(key)
        seen_ids.add(profile["id"])
        normalized.append(profile)
    return normalized


def sync_legacy_printer_fields(printing_cfg: dict) -> dict:
    updated = dict(printing_cfg)
    printers = updated.get("printers") or []
    if not printers:
        return updated
    enabled = [p for p in printers if p.get("enabled", True)]
    bw_cands = [p for p in enabled if p.get("role") in ("bw", "both")]
    bw_pick = (
        next((p for p in bw_cands if p.get("role") == "bw" and p.get("is_default")), None)
        or next((p for p in bw_cands if p.get("role") == "bw"), None)
        or next((p for p in bw_cands if p.get("is_default")), None)
        or (bw_cands[0] if bw_cands else None)
    )
    color_cands = [p for p in enabled if p.get("role") in ("color", "both") and p.get("color") is not False]
    color_pick = (
        next((p for p in color_cands if p.get("role") == "color" and p.get("is_default")), None)
        or next((p for p in color_cands if p.get("role") == "color"), None)
        or next((p for p in color_cands if p.get("is_default")), None)
        or (color_cands[0] if color_cands else None)
    )
    updated["default_printer"] = bw_pick["name"] if bw_pick else ""
    updated["color_printer"] = color_pick["name"] if color_pick else ""
    return updated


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
    used = conn.execute("UPDATE pairing_codes SET consumed_at = ? WHERE code_hash = ? AND consumed_at IS NULL",
                        (now_iso(), digest(code)))
    if used.rowcount != 1:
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
                     printers: list, active_job_id: str | None = None, last_error: str | None = None) -> bool:
    current = _live_agent(conn, agent)
    if not isinstance(printers, list) or len(printers) > 50:
        raise ValueError("Printer inventory must be a list of at most 50 printers.")
    prior_status_by_name = {
        str(p.get("name", "")).strip().lower(): str(p.get("status", "unknown"))
        for p in json.loads(current.get("printers_json") or "[]")
        if isinstance(p, dict) and p.get("name")
    }
    cleaned = []
    for printer in printers:
        if not isinstance(printer, dict) or not isinstance(printer.get("name"), str) or not printer["name"].strip():
            raise ValueError("Printer inventory is invalid.")
        name = printer["name"].strip()[:160]
        driver_name = str(printer.get("driver_name", "") or "").strip()[:120]
        status = str(printer.get("status", "unknown"))[:60]
        status_detail = str(printer.get("status_detail", "") or "").strip()[:120]
        color = printer.get("color") if isinstance(printer.get("color"), bool) else None
        rec_role = printer.get("recommended_role")
        if rec_role not in PRINTER_ROLES:
            rec_role = infer_recommended_role(name, driver_name, color)
        cleaned.append({
            "name": name,
            "status": status,
            "status_detail": status_detail,
            "is_default": bool(printer.get("is_default", False)),
            "color": color,
            "duplex": printer.get("duplex") if isinstance(printer.get("duplex"), bool) else None,
            "paper_sizes": [str(size)[:20].upper() for size in printer.get("paper_sizes", [])[:30]]
            if isinstance(printer.get("paper_sizes", []), list) else [],
            "driver_name": driver_name,
            "recommended_role": rec_role,
        })
        prev_status = prior_status_by_name.get(name.lower())
        if status in ("out_of_paper", "paper_jam", "door_open", "toner_empty", "bin_full") and prev_status != status:
            notify(
                conn, agent["shop_id"], "owner",
                f"Printer attention: {name}",
                f"{name} reported {printer_issue_label(status, status_detail)}. Waiting jobs will failover or auto-resume once ready.",
            )
    active = conn.execute(
        "SELECT id FROM print_jobs WHERE shop_id = ? AND agent_id = ? "
        "AND status IN ('claimed','downloading','submitting') LIMIT 1",
        (agent["shop_id"], agent["id"]),
    ).fetchone()
    active_job_id = active["id"] if active else None
    scan_was_requested = bool(current.get("scan_requested_at"))
    conn.execute(
        "UPDATE print_agents SET status = 'online', version = ?, printers_json = ?, active_job_id = ?, "
        "last_error = ?, scan_requested_at = NULL, last_heartbeat_at = ? WHERE id = ? AND shop_id = ? AND revoked_at IS NULL",
        (version[:40], json.dumps(cleaned, separators=(",", ":")), active_job_id,
         last_error[:500] if last_error else None, now_iso(), agent["id"], agent["shop_id"]),
    )
    return scan_was_requested


def list_agents(conn: sqlite3.Connection, shop_id: str) -> list[dict]:
    result = []
    for row in conn.execute("SELECT * FROM print_agents WHERE shop_id = ? ORDER BY created_at DESC", (shop_id,)):
        result.append({**dict(row), "printers": json.loads(row["printers_json"] or "[]"),
                       "token_hash": None})
        result[-1].pop("token_hash", None)
    return result


def discover_local_printers() -> list[dict]:
    """Scan local OS printer drivers only when explicitly allowed (local/dev workstations)."""
    if not getattr(config, "ALLOW_LOCAL_PRINTER_SCAN", False):
        return []
    try:
        from print_agent.agent import discover_printers
        raw = discover_printers()
        return [
            {
                "name": str(item.get("name", ""))[:160],
                "status": str(item.get("status", "ready"))[:60],
                "status_detail": str(item.get("status_detail", "") or "")[:120],
                "is_default": bool(item.get("is_default", False)),
                "color": item.get("color") if isinstance(item.get("color"), bool) else None,
                "duplex": item.get("duplex") if isinstance(item.get("duplex"), bool) else None,
                "paper_sizes": [str(s).upper()[:20] for s in item.get("paper_sizes", []) if s],
                "driver_name": str(item.get("driver_name", "") or "")[:120],
                "recommended_role": item.get("recommended_role") if item.get("recommended_role") in PRINTER_ROLES
                else infer_recommended_role(str(item.get("name", "")), str(item.get("driver_name", "")), item.get("color")),
                "source": "local_driver",
            }
            for item in raw if isinstance(item, dict) and item.get("name")
        ]
    except Exception:
        return []


def collect_shop_live_printers(conn: sqlite3.Connection, shop_id: str, *, include_local: bool = True) -> list[dict]:
    """Merge live driver-reported printers from active paired agents and optional local scan."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds")
    merged: dict[str, dict] = {}
    for row in conn.execute(
        "SELECT id, name, status, last_heartbeat_at, printers_json FROM print_agents "
        "WHERE shop_id = ? AND revoked_at IS NULL ORDER BY last_heartbeat_at DESC, created_at DESC",
        (shop_id,),
    ):
        is_online = row["status"] == "online" and bool(row["last_heartbeat_at"]) and row["last_heartbeat_at"] >= cutoff
        for printer in json.loads(row["printers_json"] or "[]"):
            name = printer.get("name", "").strip()
            if not name:
                continue
            key = name.lower()
            entry = {
                **printer,
                "agent_id": row["id"],
                "agent_name": row["name"],
                "agent_online": is_online,
                "status": printer.get("status", "unknown") if is_online else "agent_offline",
                "source": "agent_driver",
            }
            existing = merged.get(key)
            if existing is None or (is_online and not existing.get("agent_online")):
                merged[key] = entry
    if include_local:
        for local in discover_local_printers():
            key = local["name"].lower()
            if key not in merged:
                merged[key] = {**local, "agent_id": "", "agent_name": "Local host", "agent_online": True}
    return list(merged.values())


def _rule_allows_job(rule_role: str, job_color: str) -> bool:
    if rule_role == "both":
        return True
    if job_color == "color":
        return rule_role == "color"
    return rule_role == "bw"


def _check_hardware_compatibility(printer: dict, settings: dict) -> str | None:
    if settings.get("color") == "color" and printer.get("color") is False:
        return f"Printer '{printer['name']}' does not support color printing."
    if settings.get("sides") == "double" and printer.get("duplex") is False:
        return f"Printer '{printer['name']}' does not support duplex printing."
    paper = str(settings.get("paper_size", "A4")).upper()
    sizes = printer.get("paper_sizes") or []
    if sizes and paper not in [str(s).upper() for s in sizes]:
        return f"Printer '{printer['name']}' does not report support for {paper} paper."
    return None


def select_printer_for_job(
    shop_config: dict,
    live_printers: list[dict],
    settings: dict,
    *,
    target_printer: str | None = None,
    require_live: bool = True,
    busy_printers: set[str] | None = None,
) -> tuple[dict | None, str, bool]:
    """Choose the best printer for `settings`.

    Returns `(printer_dict | None, reason_or_error, is_hard_failure)`.
    When `is_hard_failure` is True under `require_live=True`, the job cannot proceed cleanly;
    when False and `printer_dict` is None, the job should wait in queue until a matching printer is free and ready.
    """
    printing = shop_config.get("printing") or {}
    job_color = "color" if settings.get("color") == "color" else "bw"
    needs_duplex = settings.get("sides") == "double"
    paper = str(settings.get("paper_size", "A4")).upper()
    busy_keys = {b.strip().lower() for b in (busy_printers or ()) if isinstance(b, str) and b.strip()}

    live_by_key = {
        p["name"].strip().lower(): p
        for p in live_printers
        if isinstance(p, dict) and p.get("name")
    }
    configured = list(printing.get("printers") or [])
    legacy_bw = (printing.get("default_printer") or "").strip()
    legacy_color = (printing.get("color_printer") or "").strip()

    # 1. Explicit job override (staff pinned a specific printer on this job).
    if target_printer:
        tkey = target_printer.strip().lower()
        profile = next((p for p in configured if p["name"].lower() == tkey), None)
        if profile and not profile.get("enabled", True):
            return None, f"Selected printer '{profile['name']}' is paused in shop settings.", True
        live = live_by_key.get(tkey)
        if require_live:
            if tkey in busy_keys or (live and _printer_hw_busy(live)):
                return None, f"Waiting — {target_printer} is busy printing another order.", False
            if not live or live.get("status") != "ready":
                issue = printer_issue_label(live.get("status") if live else "offline", live.get("status_detail") if live else "")
                return None, f"Waiting — {target_printer}: {issue}.", False
        effective = {**(profile or {}), **(live or {})}
        if "name" not in effective:
            effective["name"] = profile["name"] if profile else target_printer
        mismatch = _check_hardware_compatibility(effective, settings)
        if mismatch:
            return None, mismatch, True
        return effective, f"Assigned printer: {effective['name']}", False

    # 2. Configured shop printer profiles (or legacy default_printer / color_printer).
    rules: list[dict] = [dict(p) for p in configured]
    has_configured_rules = bool(rules or legacy_bw or legacy_color)
    if not rules:
        if legacy_bw and legacy_color and legacy_bw.lower() == legacy_color.lower():
            rules.append({"name": legacy_bw, "role": "both", "is_default": True, "enabled": True})
        else:
            if legacy_bw:
                rules.append({"name": legacy_bw, "role": "bw", "is_default": True, "enabled": True})
            if legacy_color:
                rules.append({"name": legacy_color, "role": "color", "is_default": False, "enabled": True})

    def _merge_rule(rule: dict, live: dict | None) -> dict:
        return {
            **rule,
            **(live or {}),
            "name": live["name"] if live else rule["name"],
            "color": rule["color"] if rule.get("color") is not None else (live.get("color") if live else None),
            "duplex": rule["duplex"] if rule.get("duplex") is not None else (live.get("duplex") if live else None),
            "paper_sizes": rule.get("paper_sizes") or (live.get("paper_sizes") if live else []) or [],
        }

    matching_rules = [r for r in rules if r.get("enabled", True) and _rule_allows_job(r.get("role", "both"), job_color)]
    if has_configured_rules and matching_rules:
        scored: list[tuple[int, dict, str]] = []
        last_mismatch: str | None = None
        offline_reasons: list[str] = []
        busy_reasons: list[str] = []
        for rule in matching_rules:
            rkey = rule["name"].strip().lower()
            live = live_by_key.get(rkey)
            label_name = rule.get("display_name") or rule["name"]
            if require_live:
                if rkey in busy_keys or (live and _printer_hw_busy(live)):
                    busy_reasons.append(f"{label_name}: busy printing another order")
                    continue
                if not live or live.get("status") != "ready":
                    issue = printer_issue_label(live.get("status") if live else "offline", live.get("status_detail") if live else "")
                    offline_reasons.append(f"{label_name}: {issue}")
                    continue
            merged = _merge_rule(rule, live)
            mismatch = _check_hardware_compatibility(merged, settings)
            if mismatch:
                last_mismatch = mismatch
                continue
            score = 0
            role = rule.get("role", "both")
            if role == job_color:
                score += 200
            elif role == "both":
                score += 100
            if (job_color == "color" and rkey == legacy_color.lower()) or (job_color == "bw" and rkey == legacy_bw.lower()):
                score += 50
            if rule.get("is_default"):
                score += 20
            if merged.get("duplex") is True and needs_duplex:
                score += 15
            if merged.get("paper_sizes") and paper in merged["paper_sizes"]:
                score += 10
            if live and live.get("status") == "ready":
                score += 5
            role_desc = "Color" if role == "color" else "B&W" if role == "bw" else "Color & B&W"
            label = f"Configured {role_desc} printer rule: {merged['name']}"
            if not live or live.get("status") != "ready":
                label += " (driver offline)"
            scored.append((score, merged, label))
        if scored:
            scored.sort(key=lambda item: item[0], reverse=True)
            _, best, label = scored[0]
            return best, label, False
        if busy_reasons:
            kind = "Color" if job_color == "color" else "B&W"
            return None, f"Printer busy ({kind}) — waiting for free slot ({'; '.join(busy_reasons)})", False
        if offline_reasons and job_color == "bw" and printing.get("fallback_to_color_on_bw_outage", False):
            # Optional failover: print B&W job in grayscale on a ready Color printer instead of holding customer pickup.
            for rule in rules:
                if not rule.get("enabled", True) or rule.get("role") != "color":
                    continue
                rkey = rule["name"].strip().lower()
                live = live_by_key.get(rkey)
                if require_live and (not live or live.get("status") != "ready" or rkey in busy_keys or _printer_hw_busy(live)):
                    continue
                merged = _merge_rule(rule, live)
                if _check_hardware_compatibility(merged, settings) is None:
                    return merged, f"Failover grayscale on {merged['name']} ({'; '.join(offline_reasons)})", False
        if last_mismatch and not offline_reasons:
            return None, last_mismatch, True
        if offline_reasons:
            kind = "Color" if job_color == "color" else "B&W"
            return None, f"Waiting ({kind}) — {'; '.join(offline_reasons)}", False

    # If shop explicitly configured rules for other roles (e.g. only 'color' while no 'bw' rule),
    # allow auto-selecting a connected driver if `auto_select_by_driver` is True and another ready driver matches.
    if not printing.get("auto_select_by_driver", True):
        kind = "Color" if job_color == "color" else "B&W"
        return None, f"No {kind} printer is configured and driver auto-selection is disabled.", True

    # 3. Driver-based automatic selection across connected drivers.
    disabled_names = {r["name"].strip().lower() for r in rules if not r.get("enabled", True)}
    ready_unfiltered = [
        p for p in live_printers
        if isinstance(p, dict) and p.get("name")
        and p["name"].strip().lower() not in disabled_names
        and (not require_live or p.get("status") == "ready")
    ]
    candidates = [
        p for p in ready_unfiltered
        if not require_live or (p["name"].strip().lower() not in busy_keys and not _printer_hw_busy(p))
    ]
    if not candidates:
        if ready_unfiltered:
            return None, "Printer busy — waiting for a connected printer to finish.", False
        return None, "No ready printer detected from connected drivers.", False

    # If shop explicitly locked a printer purely to 'bw' (e.g. Canon L3110 configured Mono-only), do not auto-route
    # color jobs onto that explicit 'bw'-only printer unless driver itself wasn't overridden; conversely if shop has an
    # explicit Color printer only, allow B&W to avoid stalling ONLY if NO explicit B&W/Both printer exists in config.
    explicit_bw_only = {r["name"].strip().lower() for r in rules if r.get("enabled", True) and r.get("role") == "bw"}
    scored_auto: list[tuple[int, dict, str]] = []
    mismatch_reasons: list[str] = []
    for p in candidates:
        pkey = p["name"].strip().lower()
        if job_color == "color" and pkey in explicit_bw_only:
            mismatch_reasons.append(f"Printer '{p['name']}' is reserved for B&W jobs.")
            continue
        mismatch = _check_hardware_compatibility(p, settings)
        if mismatch:
            mismatch_reasons.append(mismatch)
            continue
        rec_role = p.get("recommended_role") or infer_recommended_role(p["name"], p.get("driver_name", ""), p.get("color"))
        score = 0
        reason = ""
        if job_color == "color":
            if p.get("color") is True:
                score += 200
                reason = f"Auto-selected Color driver printer: {p['name']}"
            elif rec_role == "color":
                score += 120
                reason = f"Auto-selected Color printer by driver: {p['name']}"
            else:
                score += 20
                reason = f"Auto-selected ready printer: {p['name']}"
        else:
            if p.get("color") is False:
                score += 200
                reason = f"Auto-selected monochrome driver printer: {p['name']}"
            elif rec_role == "bw":
                score += 120
                reason = f"Auto-selected B&W printer by driver: {p['name']}"
            elif p.get("color") is None:
                score += 60
                reason = f"Auto-selected ready driver printer: {p['name']}"
            else:
                # Physical color printer can still print B&W in grayscale when no dedicated B&W driver is present.
                score += 10
                reason = f"Auto-selected fallback printer for B&W: {p['name']}"
        if p.get("is_default"):
            score += 30
        if p.get("duplex") is True and needs_duplex:
            score += 15
        if p.get("paper_sizes") and paper in [str(s).upper() for s in p["paper_sizes"]]:
            score += 10
        scored_auto.append((score, p, reason))

    if scored_auto:
        scored_auto.sort(key=lambda item: item[0], reverse=True)
        _, chosen, reason = scored_auto[0]
        return chosen, reason, False
    if mismatch_reasons:
        return None, mismatch_reasons[0], True
    return None, "No compatible connected printer was found for this document.", True


def routing_preview(shop_config: dict, live_printers: list[dict]) -> list[dict]:
    """Produce live B&W / Color / Duplex / A3 routing preview matrix for shop owners."""
    scenarios = [
        ("bw_a4", "B&W · A4", {"color": "bw", "sides": "single", "paper_size": "A4"}),
        ("color_a4", "Color · A4", {"color": "color", "sides": "single", "paper_size": "A4"}),
        ("bw_duplex", "B&W · Double-sided", {"color": "bw", "sides": "double", "paper_size": "A4"}),
        ("color_a3", "Color · A3", {"color": "color", "sides": "single", "paper_size": "A3"}),
    ]
    rows = []
    has_live = any(p.get("status") == "ready" for p in live_printers)
    for key, label, sample in scenarios:
        printer, reason, err = select_printer_for_job(shop_config, live_printers, sample, require_live=has_live)
        if printer is None and has_live:
            # Check whether a configured profile exists but is simply offline right now
            cfg_match, cfg_reason, cfg_err = select_printer_for_job(shop_config, live_printers, sample, require_live=False)
            rows.append({
                "key": key, "label": label,
                "printer": cfg_match["name"] if cfg_match else None,
                "status": "offline" if (cfg_match and not err) else "unmatched",
                "reason": reason or cfg_reason,
                "warning": err or cfg_err,
            })
        else:
            rows.append({
                "key": key, "label": label,
                "printer": printer["name"] if printer else None,
                "status": "ready" if (printer and has_live) else "configured" if printer else "unmatched",
                "reason": reason,
                "warning": err,
            })
    return rows


def list_shop_printers(conn: sqlite3.Connection, shop_id: str, shop_config: dict) -> dict:
    live = collect_shop_live_printers(conn, shop_id, include_local=True)
    live_map = {p["name"].strip().lower(): p for p in live}
    configured = []
    issue_printers = []
    for raw in shop_config["printing"].get("printers") or []:
        drv = live_map.get(raw["name"].strip().lower())
        drv_status = drv["status"] if drv else "not_connected"
        drv_detail = drv.get("status_detail", "") if drv else ""
        configured.append({
            **raw,
            "driver_status": drv_status,
            "driver_detail": drv_detail,
            "agent_name": drv.get("agent_name", "") if drv else "",
            "agent_online": bool(drv and drv.get("agent_online")),
            "driver_detected": drv,
        })
        if raw.get("enabled", True) and drv_status in ("out_of_paper", "paper_jam", "door_open", "toner_empty", "bin_full", "paused", "offline", "agent_offline"):
            issue_printers.append({
                "name": raw.get("display_name") or raw["name"],
                "queue_name": raw["name"],
                "status": drv_status,
                "detail": printer_issue_label(drv_status, drv_detail),
            })
    seen_issues = {item["queue_name"].strip().lower() for item in issue_printers}
    for drv in live:
        qkey = drv["name"].strip().lower()
        if drv.get("status") in ("out_of_paper", "paper_jam", "door_open", "toner_empty", "bin_full", "paused", "offline") and qkey not in seen_issues:
            issue_printers.append({
                "name": drv["name"],
                "queue_name": drv["name"],
                "status": drv["status"],
                "detail": printer_issue_label(drv["status"], drv.get("status_detail")),
            })
    configured_names = {p["name"].strip().lower() for p in configured}
    discovered_unconfigured = [p for p in live if p["name"].strip().lower() not in configured_names]
    return {
        "printers": configured,
        "discovered": live,
        "unconfigured": discovered_unconfigured,
        "issue_printers": issue_printers,
        "routing_preview": routing_preview(shop_config, live),
        "printing": shop_config["printing"],
        "local_scan_enabled": bool(getattr(config, "ALLOW_LOCAL_PRINTER_SCAN", False)),
    }


@atomic_operation
def detect_shop_printers(conn: sqlite3.Connection, shop_id: str, actor_id: str) -> dict:
    """Trigger an immediate local + paired-agent printer scan and return diagnostics."""
    now = now_iso()
    conn.execute(
        "UPDATE print_agents SET scan_requested_at = ? WHERE shop_id = ? AND revoked_at IS NULL",
        (now, shop_id),
    )
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds")
    online_agents = conn.execute(
        "SELECT count(*) FROM print_agents WHERE shop_id = ? AND revoked_at IS NULL "
        "AND status = 'online' AND last_heartbeat_at >= ?",
        (shop_id, cutoff),
    ).fetchone()[0]
    inventory = list_shop_printers(conn, shop_id, shop_settings(conn, shop_id))
    detected_count = len(inventory["discovered"])
    unconfigured_count = len(inventory["unconfigured"])
    issue_count = len(inventory["issue_printers"])
    local_ok = bool(getattr(config, "ALLOW_LOCAL_PRINTER_SCAN", False))
    if detected_count:
        msg = f"Detected {detected_count} printer(s)"
        if unconfigured_count:
            msg += f" ({unconfigured_count} ready to add)"
        if issue_count:
            msg += f" · {issue_count} printer alert(s) reported"
    elif online_agents > 0:
        msg = "Print Agent is online, but no OS printers were reported by Windows/CUPS yet."
    elif local_ok:
        msg = "No OS printers were found on this machine. Check printer power/USB cable, OS spooler, or pair the shop PC's Print Agent."
    else:
        msg = "Host driver scan is disabled in hosted mode. Run Print Agent (`python3 print_agent/agent.py run`) on the shop computer to detect connected printers."
    log_action(conn, shop_id, actor_id, "printer.detected", "printer", None, {
        "detected": detected_count, "unconfigured": unconfigured_count, "online_agents": online_agents,
    })
    return {
        **inventory,
        "detection": {
            "scanned_at": now,
            "local_scan_enabled": local_ok,
            "host_os": "Windows" if os.name == "nt" else ("macOS" if sys.platform == "darwin" else "Linux / CUPS"),
            "online_agents": online_agents,
            "detected_count": detected_count,
            "unconfigured_count": unconfigured_count,
            "issue_count": issue_count,
            "message": msg,
        },
    }


@atomic_operation
def add_shop_printer(conn: sqlite3.Connection, shop_id: str, actor_id: str, payload: dict) -> dict:
    current = shop_settings(conn, shop_id)
    printing_cfg = json.loads(json.dumps(current["printing"]))
    printers = list(printing_cfg.get("printers") or [])
    new_profile = normalize_printer_profile(payload)
    if any(p["name"].lower() == new_profile["name"].lower() for p in printers):
        raise ValueError(f"Printer '{new_profile['name']}' is already configured.")
    if new_profile["is_default"]:
        for p in printers:
            if p.get("role") == new_profile["role"] or p.get("role") == "both":
                p["is_default"] = False
    elif not printers and new_profile["role"] in ("bw", "both"):
        new_profile["is_default"] = True
    printers.append(new_profile)
    if len(printers) > 50:
        raise ValueError("A shop can configure at most 50 printers.")
    printing_cfg["printers"] = printers
    printing_cfg = sync_legacy_printer_fields(printing_cfg)
    save_setting(conn, shop_id, "printing", printing_cfg, actor_id, tuple(DEFAULT_SETTINGS))
    log_action(conn, shop_id, actor_id, "printer.added", "printer", new_profile["id"],
               {"name": new_profile["name"], "role": new_profile["role"]})
    invalidate_shop(shop_id)
    return new_profile


@atomic_operation
def update_shop_printer(conn: sqlite3.Connection, shop_id: str, actor_id: str, printer_id: str, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("Printer update must be an object.")
    current = shop_settings(conn, shop_id)
    printing_cfg = json.loads(json.dumps(current["printing"]))
    printers = list(printing_cfg.get("printers") or [])
    idx = next((i for i, p in enumerate(printers) if p.get("id") == printer_id), None)
    if idx is None:
        raise ValueError("Configured printer not found.")
    merged = {**printers[idx], **{k: v for k, v in patch.items() if k != "id"}}
    updated = normalize_printer_profile(merged, existing_id=printer_id)
    for i, other in enumerate(printers):
        if i != idx and other["name"].lower() == updated["name"].lower():
            raise ValueError(f"Another printer is already using queue name '{updated['name']}'.")
    if updated["is_default"]:
        for i, other in enumerate(printers):
            if i != idx and (other.get("role") == updated["role"] or updated["role"] == "both"):
                other["is_default"] = False
    printers[idx] = updated
    printing_cfg["printers"] = printers
    printing_cfg = sync_legacy_printer_fields(printing_cfg)
    save_setting(conn, shop_id, "printing", printing_cfg, actor_id, tuple(DEFAULT_SETTINGS))
    log_action(conn, shop_id, actor_id, "printer.updated", "printer", printer_id,
               {"name": updated["name"], "role": updated["role"], "enabled": updated["enabled"]})
    invalidate_shop(shop_id)
    return updated


@atomic_operation
def delete_shop_printer(conn: sqlite3.Connection, shop_id: str, actor_id: str, printer_id: str) -> dict:
    current = shop_settings(conn, shop_id)
    printing_cfg = json.loads(json.dumps(current["printing"]))
    printers = list(printing_cfg.get("printers") or [])
    target = next((p for p in printers if p.get("id") == printer_id), None)
    if target is None:
        raise ValueError("Configured printer not found.")
    remaining = [p for p in printers if p.get("id") != printer_id]
    printing_cfg["printers"] = remaining
    if remaining:
        printing_cfg = sync_legacy_printer_fields(printing_cfg)
    else:
        if printing_cfg.get("default_printer", "").lower() == target["name"].lower():
            printing_cfg["default_printer"] = ""
        if printing_cfg.get("color_printer", "").lower() == target["name"].lower():
            printing_cfg["color_printer"] = ""
    save_setting(conn, shop_id, "printing", printing_cfg, actor_id, tuple(DEFAULT_SETTINGS))
    log_action(conn, shop_id, actor_id, "printer.removed", "printer", printer_id, {"name": target["name"]})
    invalidate_shop(shop_id)
    return target


@atomic_operation
def auto_configure_printers(conn: sqlite3.Connection, shop_id: str, actor_id: str, payload: dict | None = None) -> dict:
    """Import connected driver printers, classify B&W vs Color automatically, and optionally enable automation."""
    opts = payload if isinstance(payload, dict) else {}
    current = shop_settings(conn, shop_id)
    printing_cfg = json.loads(json.dumps(current["printing"]))
    live = collect_shop_live_printers(conn, shop_id, include_local=True)
    if not live:
        raise ValueError("No connected printers detected from agents or local drivers yet.")

    existing = list(printing_cfg.get("printers") or [])
    by_key = {p["name"].strip().lower(): p for p in existing}

    # Determine classification across detected drivers: if only one printer exists and supports color, set 'both';
    # if both mono/bw and color printers exist, classify each accordingly!
    roles_hint = [p.get("recommended_role") or infer_recommended_role(p["name"], p.get("driver_name", ""), p.get("color")) for p in live]
    has_explicit_bw = any(p.get("color") is False or r == "bw" for p, r in zip(live, roles_hint))
    added = 0
    for drv, hint in zip(live, roles_hint):
        key = drv["name"].strip().lower()
        if key in by_key:
            # Refresh driver metadata without clobbering owner's chosen role/display_name
            prof = by_key[key]
            prof["driver_name"] = drv.get("driver_name", prof.get("driver_name", ""))[:120]
            if not prof.get("paper_sizes") and drv.get("paper_sizes"):
                prof["paper_sizes"] = drv["paper_sizes"]
            continue
        if len(live) == 1 and (drv.get("color") is True or hint == "color"):
            role = "both"
        elif drv.get("color") is False or hint == "bw":
            role = "bw"
        elif drv.get("color") is True or (hint == "color" and (has_explicit_bw or len(live) > 1)):
            role = "color"
        else:
            role = "both"
        profile = normalize_printer_profile({
            "name": drv["name"],
            "display_name": drv["name"],
            "role": role,
            "color": drv.get("color"),
            "duplex": drv.get("duplex"),
            "paper_sizes": drv.get("paper_sizes") or ["A4"],
            "is_default": bool(drv.get("is_default")) or (role == "bw"),
            "enabled": True,
            "driver_name": drv.get("driver_name", ""),
            "source": "driver",
        })
        existing.append(profile)
        by_key[key] = profile
        added += 1

    printing_cfg["printers"] = existing[:50]
    printing_cfg["auto_select_by_driver"] = True
    if opts.get("enable_automatic"):
        printing_cfg["mode"] = "automatic"
        printing_cfg["automatic_enabled"] = True
        if "manual_approval" in opts:
            printing_cfg["manual_approval"] = bool(opts["manual_approval"])
    printing_cfg = sync_legacy_printer_fields(printing_cfg)
    save_setting(conn, shop_id, "printing", printing_cfg, actor_id, tuple(DEFAULT_SETTINGS))
    log_action(conn, shop_id, actor_id, "printer.auto_configured", "shop_setting", "printing",
               {"added": added, "total": len(printing_cfg["printers"])})
    invalidate_shop(shop_id)
    updated_cfg = {**current, "printing": printing_cfg}
    return {**list_shop_printers(conn, shop_id, updated_cfg), "added": added}



@atomic_operation
def create_print_jobs(conn: sqlite3.Connection, shop_id: str, order_id: str, method: str,
                      actor_id: str | None, shop_config: dict, risk_confirmed: bool = False,
                      reprint_confirmed: bool = False, retry_confirmed: bool = False,
                      printer_overrides: dict | None = None) -> list[dict]:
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
    overrides = printer_overrides if isinstance(printer_overrides, dict) else {}
    live_printers = collect_shop_live_printers(conn, shop_id, include_local=True) if method == "automatic" else []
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
        override_name = overrides.get(document["id"])
        target_printer = None
        routing_reason = None
        if method == "automatic":
            if isinstance(override_name, str) and override_name.strip():
                clean_override = _clean_text(override_name, "Printer", 160)
                _, override_msg, override_err = select_printer_for_job(
                    shop_config, live_printers, settings, target_printer=clean_override, require_live=False,
                )
                if override_err:
                    raise ValueError(override_msg)
                target_printer = clean_override
                routing_reason = override_msg
            else:
                preview_printer, preview_reason, _ = select_printer_for_job(
                    shop_config, live_printers, settings, require_live=False,
                )
                routing_reason = preview_reason or (f"Predicted: {preview_printer['name']}" if preview_printer else "Auto-match at print time")
        job_id = str(uuid.uuid4())
        dedupe = f"{order_id}:{document['id']}:{method}:{previous_attempts + 1}"
        conn.execute(
            "INSERT INTO print_jobs(id, shop_id, order_id, document_id, method, status, dedupe_key, attempts, "
            "target_printer, pinned_printer, routing_reason, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)",
            (job_id, shop_id, order_id, document["id"], method, dedupe, previous_attempts,
             target_printer, target_printer, routing_reason, now_iso(), now_iso()),
        )
        conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, state, detail, created_at) VALUES (?, ?, ?, 'queued', ?, ?)",
                     (str(uuid.uuid4()), shop_id, job_id, f"Approved by {actor_id or 'automation'}", now_iso()))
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
def set_job_printer(conn: sqlite3.Connection, shop_id: str, job_id: str, printer_name: str | None, actor_id: str) -> dict:
    job = conn.execute("SELECT * FROM print_jobs WHERE shop_id = ? AND id = ?", (shop_id, job_id)).fetchone()
    if not job:
        raise ValueError("Print job not found.")
    if job["method"] != "automatic" or job["status"] not in ("queued", "paused"):
        raise ValueError("Target printer can only be changed on queued or paused automatic jobs.")
    doc = conn.execute("SELECT settings_json FROM documents WHERE shop_id = ? AND id = ?", (shop_id, job["document_id"])).fetchone()
    doc_settings = json.loads(doc["settings_json"]) if doc else {}
    shop_cfg = shop_settings(conn, shop_id)
    live = collect_shop_live_printers(conn, shop_id, include_local=True)
    clean_name = _clean_text(printer_name, "Printer", 160) if printer_name else None
    if clean_name:
        _, reason, is_err = select_printer_for_job(shop_cfg, live, doc_settings, target_printer=clean_name, require_live=False)
        if is_err:
            raise ValueError(reason)
        target_val, reason_val = clean_name, reason
    else:
        matched, reason, _ = select_printer_for_job(shop_cfg, live, doc_settings, require_live=False)
        target_val, reason_val = None, reason
    conn.execute(
        "UPDATE print_jobs SET target_printer = ?, pinned_printer = ?, routing_reason = ?, updated_at = ? WHERE shop_id = ? AND id = ?",
        (target_val, target_val, reason_val, now_iso(), shop_id, job_id),
    )
    log_action(conn, shop_id, actor_id, "print.job.printer_changed", "print_job", job_id, {"printer": target_val or "auto"})
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


def _release_job_for_retry(conn: sqlite3.Connection, job: dict, reason: str, *,
                           delay_seconds: int = 5, preserve_attempt: bool = False) -> dict:
    timestamp = now_iso()
    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat(timespec="seconds")
    pinned = job["pinned_printer"] if "pinned_printer" in candidate_keys(job) else None
    attempts_sql = "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, " if preserve_attempt else ""
    conn.execute(
        "UPDATE print_jobs SET status = 'queued', agent_id = NULL, target_printer = ?, "
        f"{attempts_sql}"
        "retry_after = ?, routing_reason = ?, error_message = NULL, updated_at = ? WHERE id = ?",
        (pinned, retry_at, reason[:300], timestamp, job["id"]),
    )
    conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ? AND active_job_id = ?",
                 (job["agent_id"], job["id"]))
    _set_order_state(conn, job["shop_id"], job["order_id"], "queued")
    conn.execute(
        "INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, detail, created_at) "
        "VALUES (?, ?, ?, ?, 'requeued', ?, ?)",
        (str(uuid.uuid4()), job["shop_id"], job["id"], job["agent_id"], reason[:500], timestamp),
    )
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job["id"],)).fetchone())


def candidate_keys(row) -> tuple[str, ...]:
    return tuple(row.keys()) if hasattr(row, "keys") else tuple(row)


@atomic_operation
def claim_next_job(conn: sqlite3.Connection, agent: dict, shop_config: dict) -> dict | None:
    agent = _live_agent(conn, agent)
    if not shop_config["printing"].get("automatic_enabled", False):
        return None
    stale_before = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat(timespec="seconds")
    stale = conn.execute(
        "SELECT * FROM print_jobs WHERE shop_id = ? AND status IN ('claimed', 'downloading') AND updated_at < ?",
        (agent["shop_id"], stale_before),
    ).fetchall()
    auto_retry = bool(shop_config["printing"].get("auto_retry_on_error", True))
    max_attempts = max(0, int(shop_config["printing"].get("retry_limit", 2)))
    for job in stale:
        if auto_retry and job["attempts"] <= max_attempts:
            _release_job_for_retry(
                conn, dict(job),
                "Auto-requeued: previous Print Agent lost connection before spooling.",
                delay_seconds=5,
            )
            log_action(conn, agent["shop_id"], None, "print_agent.stale_requeued", "print_job", job["id"])
        else:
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
    printers = json.loads(agent.get("printers_json") or "[]")
    if not printers:
        return None
    busy_printers = {
        p["name"].strip().lower()
        for p in printers
        if isinstance(p, dict) and p.get("name") and _printer_hw_busy(p)
    }
    busy_printers.update(
        row[0].strip().lower()
        for row in conn.execute(
            "SELECT DISTINCT target_printer FROM print_jobs "
            "WHERE shop_id = ? AND target_printer IS NOT NULL AND status IN ('claimed','downloading','submitting','printing')",
            (agent["shop_id"],),
        )
        if row[0] and row[0].strip()
    )
    now = now_iso()
    candidates = conn.execute(
        "SELECT j.*, o.ticket, o.payment_status, d.original_name, d.storage_name, d.mime_type, d.size_bytes, "
        "d.page_count, d.settings_json FROM print_jobs j JOIN orders o ON o.id = j.order_id AND o.shop_id = j.shop_id "
        "JOIN documents d ON d.id = j.document_id AND d.shop_id = j.shop_id "
        "WHERE j.shop_id = ? AND j.method = 'automatic' AND j.status = 'queued' AND o.payment_status = 'paid' AND o.status != 'cancelled' "
        "AND coalesce(j.retry_after, '') <= ? AND d.storage_name NOT LIKE 'expired-%' AND d.needs_review = 0 "
        f"AND NOT EXISTS (SELECT 1 FROM print_jobs j2 WHERE j2.shop_id = j.shop_id AND j2.document_id = j.document_id "
        f"AND j2.id != j.id AND j2.status IN {ACTIVE_JOB_STATES}) "
        "AND NOT EXISTS (SELECT 1 FROM payments p JOIN refunds r ON r.payment_id = p.id AND r.shop_id = p.shop_id "
        "WHERE p.order_id = o.id AND p.shop_id = o.shop_id AND p.status IN ('paid','captured') "
        "AND r.status NOT IN ('failed','rejected') GROUP BY p.id HAVING sum(r.amount_paise) >= p.amount_paise) "
        "ORDER BY j.priority DESC, j.created_at ASC LIMIT 15",
        (agent["shop_id"], now),
    ).fetchall()
    if not candidates:
        return None

    chosen_candidate = None
    chosen_printer = None
    chosen_reason = ""
    chosen_settings = None
    for candidate in candidates:
        settings = json.loads(candidate["settings_json"])
        pinned = candidate["pinned_printer"] if "pinned_printer" in candidate.keys() else candidate["target_printer"]
        printer, reason, is_hard = select_printer_for_job(
            shop_config, printers, settings, target_printer=pinned, require_live=True, busy_printers=busy_printers,
        )
        if printer is not None:
            chosen_candidate = candidate
            chosen_printer = printer
            chosen_reason = reason
            chosen_settings = settings
            break
        if is_hard:
            conn.execute(
                "UPDATE print_jobs SET status = 'failed', error_message = ?, routing_reason = ?, updated_at = ? WHERE id = ?",
                (reason[:500], reason[:300], now_iso(), candidate["id"]),
            )
            notify(conn, agent["shop_id"], "owner", "Automatic print blocked", reason[:400], candidate["order_id"])
        elif reason and candidate["routing_reason"] != reason[:300]:
            # Surface live hardware wait status (e.g. out of paper) immediately on the dashboard queue.
            conn.execute(
                "UPDATE print_jobs SET routing_reason = ? WHERE id = ?",
                (reason[:300], candidate["id"]),
            )

    if not chosen_candidate or not chosen_printer:
        return None

    changed = conn.execute(
        "UPDATE print_jobs SET status = 'claimed', agent_id = ?, attempts = attempts + 1, "
        "target_printer = ?, retry_after = NULL, routing_reason = ?, updated_at = ? WHERE id = ? AND status = 'queued'",
        (agent["id"], chosen_printer["name"], chosen_reason[:300], now_iso(), chosen_candidate["id"]),
    ).rowcount
    if changed != 1:
        return None
    conn.execute("UPDATE print_agents SET active_job_id = ? WHERE id = ?", (chosen_candidate["id"], agent["id"]))
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, detail, created_at) VALUES (?, ?, ?, ?, 'claimed', ?, ?)",
                 (str(uuid.uuid4()), agent["shop_id"], chosen_candidate["id"], agent["id"], chosen_reason[:500], now_iso()))
    invalidate_shop(agent["shop_id"])
    from .layout import artifact_page_count, landscape, side_count
    composed = "pages_per_sheet" in chosen_settings
    printed_sides = side_count(selected_page_count(chosen_settings.get("page_selection", "all"), chosen_candidate["page_count"]), chosen_settings) if composed else chosen_candidate["page_count"]
    output_pages = artifact_page_count(printed_sides, chosen_settings) if composed else printed_sides
    agent_settings = {**chosen_settings, "page_selection": "all", "pages_per_sheet": 1,
                      "orientation": "landscape" if landscape(chosen_settings) else "portrait"} if composed else chosen_settings
    return {"id": chosen_candidate["id"], "ticket": chosen_candidate["ticket"], "name": chosen_candidate["original_name"],
            "mime_type": "application/pdf" if composed else chosen_candidate["mime_type"], "page_count": output_pages,
            "settings": agent_settings, "printer": chosen_printer["name"], "routing_reason": chosen_reason,
            "download_path": f"/api/agent/jobs/{chosen_candidate['id']}/document"}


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


def _finalize_completed_job(
    conn: sqlite3.Connection, shop_id: str, job: dict, actor_label: str, *,
    attempt_state: str = "physically_confirmed", detail: str = "",
    order_done_status: str = "completed", notify_title: str = "Print jobs completed",
    notify_message: str = "All document print jobs were confirmed by shop staff.",
    log_event: str = "print.physically_confirmed", binding_confirmed: bool = False,
) -> dict:
    job_id = job["id"]
    timestamp = now_iso()
    conn.execute("UPDATE print_jobs SET status = 'completed', updated_at = ? WHERE id = ?", (timestamp, job_id))
    conn.execute(
        "INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), shop_id, job_id, job.get("agent_id"), attempt_state, detail or f"Confirmed by {actor_label}", timestamp),
    )
    conn.execute("UPDATE print_agents SET active_job_id = NULL WHERE id = ? AND active_job_id = ?", (job.get("agent_id"), job_id))
    unfinished = conn.execute(
        "SELECT 1 FROM documents d WHERE d.shop_id = ? AND d.order_id = ? AND NOT EXISTS "
        "(SELECT 1 FROM print_jobs j WHERE j.shop_id = d.shop_id AND j.document_id = d.id "
        "AND j.order_id = d.order_id AND j.status = 'completed') LIMIT 1",
        (shop_id, job["order_id"]),
    ).fetchone()
    active = conn.execute(
        f"SELECT 1 FROM print_jobs WHERE shop_id = ? AND order_id = ? AND status IN {ACTIVE_JOB_STATES}",
        (shop_id, job["order_id"]),
    ).fetchone()
    if not unfinished and not active:
        _set_order_state(conn, shop_id, job["order_id"], order_done_status)
        notify(conn, shop_id, "owner", notify_title, notify_message, job["order_id"])
    log_action(conn, shop_id, None if actor_label.startswith("agent:") else actor_label,
               log_event, "print_job", job_id, {"binding_confirmed": binding_confirmed})
    return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())


@atomic_operation
def report_job(conn: sqlite3.Connection, agent: dict, job_id: str, state: str,
               detail: str = "", spooler_job_id: str | None = None) -> dict:
    _live_agent(conn, agent)
    if not isinstance(detail, str) or (spooler_job_id is not None and
                                      (not isinstance(spooler_job_id, str) or len(spooler_job_id) > 200)):
        raise ValueError("Invalid print job report details.")
    if state not in ("submission_started", "submitted", "failed", "spooler_reported", "requeue"):
        raise ValueError("Unsupported print agent job state.")
    job = conn.execute("SELECT * FROM print_jobs WHERE id = ? AND shop_id = ? AND agent_id = ?",
                       (job_id, agent["shop_id"], agent["id"])).fetchone()
    if not job:
        # Handle idempotent retry of requeue after agent_id was already cleared cleanly.
        if state == "requeue":
            existing = conn.execute("SELECT * FROM print_jobs WHERE id = ? AND shop_id = ?", (job_id, agent["shop_id"])).fetchone()
            if existing and existing["status"] == "queued":
                return dict(existing)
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
    if state in ("failed", "requeue") and job["status"] not in ("claimed", "downloading"):
        raise ValueError("This job cannot accept that update.")
    timestamp = now_iso()
    shop_cfg = shop_settings(conn, agent["shop_id"])
    printing_cfg = shop_cfg["printing"]
    if state == "requeue":
        is_hardware_wait = detail.startswith("Waiting:")
        can_retry = bool(printing_cfg.get("auto_retry_on_error", True))
        if can_retry and (is_hardware_wait or job["attempts"] <= max(0, int(printing_cfg.get("retry_limit", 2)))):
            requeued = _release_job_for_retry(
                conn, dict(job),
                detail[:300] or "Auto-requeued before spooler submission.",
                delay_seconds=5 if is_hardware_wait else 15,
                preserve_attempt=is_hardware_wait,
            )
            log_action(conn, agent["shop_id"], None, "print_agent.requeue", "print_job", job_id,
                       {"hardware_wait": is_hardware_wait})
            return requeued
        state = "failed"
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
        if printing_cfg.get("auto_complete_unattended", False):
            doc = conn.execute("SELECT settings_json FROM documents WHERE shop_id = ? AND id = ?",
                               (agent["shop_id"], job["document_id"])).fetchone()
            binding_required = bool(doc and "binding" in json.loads(doc["settings_json"]).get("add_ons", []))
            if not binding_required:
                return _finalize_completed_job(
                    conn, agent["shop_id"], dict(job), f"agent:{agent['id'][:8]}",
                    attempt_state="auto_completed",
                    detail=f"Auto-completed cleanly via unattended spooler submission ({job['target_printer'] or 'agent'})",
                    order_done_status="ready_for_collection",
                    notify_title="Order ready for pickup",
                    notify_message="All non-binding jobs were submitted cleanly to the printer and marked ready for pickup.",
                    log_event="print.auto_completed",
                )
        invalidate_shop(agent["shop_id"])
        return dict(conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone())
    conn.execute("INSERT INTO print_job_attempts(id, shop_id, print_job_id, agent_id, state, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (str(uuid.uuid4()), agent["shop_id"], job_id, agent["id"], state, detail[:500] or None, timestamp))
    log_action(conn, agent["shop_id"], None, f"print_agent.{state}", "print_job", job_id)
    invalidate_shop(agent["shop_id"])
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
    return _finalize_completed_job(
        conn, shop_id, dict(job), actor_id,
        detail=f"Confirmed by {actor_id}" + ("; binding confirmed" if binding_required else ""),
        binding_confirmed=binding_required,
    )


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


ACTIVE_QUEUE_ORDER_STATUSES = (
    "confirmed",
    "queued",
    "preparing_documents",
    "ready_for_printing",
    "printing",
    "partially_completed",
)


def _printer_hw_busy(printer: dict) -> bool:
    status = str(printer.get("status") or "").strip().lower()
    detail = str(printer.get("status_detail") or "").strip().lower()
    return status in ("printing", "busy", "processing") or detail in ("printing", "busy", "processing")


def shop_queue_snapshot(conn: sqlite3.Connection, shop_id: str, *, order_id: str | None = None) -> dict:
    """Compute real-time print queue depth, busy/ready printer status, and per-order token position."""
    ver = CACHE.version(f"shop:{shop_id}")
    cache_key = f"queue_snap:{shop_id}:v{ver}:{db_cache_stamp(conn)}"
    base = CACHE.get_json(cache_key)
    if base is None:
        settings = shop_settings(conn, shop_id)
        printing = settings.get("printing") or {}
        live_printers = collect_shop_live_printers(conn, shop_id, include_local=False)
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT o.id, o.ticket, o.status, o.created_at, "
                "coalesce(max(j.priority), 0) AS max_prio, "
                "min(CASE WHEN j.status IN ('printing','claimed','downloading','submitting') THEN 0 "
                "         WHEN j.status IN ('submitted','spooler_reported') THEN 1 ELSE 2 END) AS active_rank, "
                "max(j.target_printer) AS target_printer, "
                "max(j.routing_reason) AS routing_reason "
                "FROM orders o "
                "LEFT JOIN print_jobs j ON j.shop_id = o.shop_id AND j.order_id = o.id "
                f"AND j.status IN {ACTIVE_JOB_STATES} "
                "WHERE o.shop_id = ? "
                "AND o.status IN ('confirmed','queued','preparing_documents','ready_for_printing','printing','partially_completed') "
                "GROUP BY o.id, o.ticket, o.status, o.created_at "
                "ORDER BY max_prio DESC, o.created_at ASC, o.ticket ASC, o.id ASC LIMIT 200",
                (shop_id,),
            )
        ]
        server_busy_printers = {
            row["target_printer"].strip().lower()
            for row in rows
            if row["active_rank"] == 0 and row.get("target_printer")
        }
        printers_summary = []
        seen_keys: set[str] = set()
        live_by_key = {p["name"].strip().lower(): p for p in live_printers if isinstance(p, dict) and p.get("name")}
        for prof in (printing.get("printers") or []):
            if not prof.get("enabled", True):
                continue
            pname = prof.get("name", "").strip()
            if not pname:
                continue
            pkey = pname.lower()
            seen_keys.add(pkey)
            live = live_by_key.get(pkey)
            if live and (_printer_hw_busy(live) or pkey in server_busy_printers):
                pstate = "printing"
            elif live and live.get("status") == "ready":
                pstate = "busy" if pkey in server_busy_printers else "ready"
            elif not live or live.get("status") in ("offline", "agent_offline"):
                pstate = "offline"
            else:
                pstate = "attention"
            printers_summary.append({
                "name": prof.get("display_name") or pname,
                "role": prof.get("role", "both"),
                "state": pstate,
            })
        for live in live_printers:
            lname = live.get("name", "").strip()
            lkey = lname.lower()
            if not lname or lkey in seen_keys:
                continue
            if _printer_hw_busy(live) or lkey in server_busy_printers:
                lstate = "printing"
            elif live.get("status") == "ready":
                lstate = "busy" if lkey in server_busy_printers else "ready"
            elif live.get("status") in ("offline", "agent_offline"):
                lstate = "offline"
            else:
                lstate = "attention"
            printers_summary.append({
                "name": lname,
                "role": live.get("recommended_role") or ("color" if live.get("color") else "bw"),
                "state": lstate,
            })

        printing_rows = [r for r in rows if r["status"] == "printing" or r["active_rank"] == 0]
        printing_now = len(printing_rows)
        active_orders = len(rows)
        waiting_count = max(0, active_orders - printing_now)
        any_printer_busy = printing_now > 0 or any(p["state"] in ("printing", "busy") for p in printers_summary)
        any_printer_ready = any(p["state"] == "ready" for p in printers_summary)
        any_printer_issue = any(p["state"] == "attention" for p in printers_summary)
        if not printers_summary and not printing.get("automatic_enabled", False):
            printer_state = "printing" if printing_now > 0 else "manual"
        elif any_printer_busy and not any_printer_ready:
            printer_state = "printing"
        elif any_printer_ready:
            printer_state = "printing" if printing_now > 0 else "ready"
        elif any_printer_issue:
            printer_state = "busy_issue"
        else:
            printer_state = "printing" if printing_now > 0 else "offline"

        base = {
            "active_orders": active_orders,
            "printing_now": printing_now,
            "waiting_count": waiting_count,
            "printer_state": printer_state,
            "currently_printing_ticket": printing_rows[0]["ticket"] if printing_rows else None,
            "printers": printers_summary[:8],
            "line": [
                {
                    "id": r["id"],
                    "ticket": r["ticket"],
                    "status": r["status"],
                    "active_rank": r["active_rank"],
                    "target_printer": r["target_printer"],
                    "routing_reason": r["routing_reason"],
                }
                for r in rows
            ],
        }
        CACHE.set_json(cache_key, base, ttl_seconds=2)

    line = base["line"]
    public_summary = {
        "active_orders": base["active_orders"],
        "printing_now": base["printing_now"],
        "waiting_count": base["waiting_count"],
        "printer_state": base["printer_state"],
        "currently_printing_ticket": base["currently_printing_ticket"],
        "printers": base["printers"],
    }
    if order_id is None:
        return {**public_summary, "line_tickets": [item["ticket"] for item in line[:6]]}

    idx = next((i for i, item in enumerate(line) if item["id"] == order_id), None)
    if idx is not None:
        entry = line[idx]
        is_printing = entry["status"] == "printing" or entry["active_rank"] == 0
        ahead_tickets = [item["ticket"] for item in line[:idx][:6]]
        wait_reason = (
            entry["routing_reason"]
            if entry.get("routing_reason") and "busy" in entry["routing_reason"].lower()
            else (
                "Printing your order now"
                if is_printing
                else (
                    f"Waiting in queue ({idx} order{'s' if idx != 1 else ''} ahead while printer finishes current job)"
                    if idx > 0 or base["printer_state"] == "printing"
                    else "Next up — printer is free and ready"
                )
            )
        )
        return {
            **public_summary,
            "in_queue": True,
            "position": idx + 1,
            "ahead_count": idx,
            "total_in_line": len(line),
            "ahead_tickets": ahead_tickets,
            "assigned_printer": entry["target_printer"],
            "wait_reason": wait_reason,
        }

    return {
        **public_summary,
        "in_queue": False,
        "position": None,
        "ahead_count": len(line),
        "total_in_line": len(line),
        "ahead_tickets": [item["ticket"] for item in line[:6]],
        "assigned_printer": None,
        "wait_reason": "",
    }

