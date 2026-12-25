"""Plans, usage limits and Blue Quire's own income.

A shop's plan is never stored: it is derived from the payment ledger and its
free first month, so voiding a wrong entry corrects the plan and every report.
"""
from __future__ import annotations

import calendar
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .accounts import log_action, notify
from .db import atomic_operation, now_iso
from .upi import clean_upi_id, payment_request

IST = ZoneInfo("Asia/Kolkata")
MONTH_CHOICES = (1, 3, 6, 12)
METHODS = ("upi", "bank", "cash", "other", "complimentary")
MAX_AMOUNT_PAISE = 100_000_000
RULE_LIMITS = {
    "trial_days": (0, 365), "grace_days": (0, 60),
    "warn_percent": (1, 100), "pause_percent": (100, 1000),
    "extra_orders": (1, 100000), "extra_pages": (1, 10_000_000), "extra_price_paise": (0, MAX_AMOUNT_PAISE),
}


class BillingNotFound(ValueError):
    pass


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _add_months(moment: datetime, months: int) -> datetime:
    """Same India-time day N months later, clipped to the month's last day."""
    local = moment.astimezone(IST)
    index = local.year * 12 + local.month - 1 + months
    year, month = divmod(index, 12)
    day = min(local.day, calendar.monthrange(year, month + 1)[1])
    return local.replace(year=year, month=month + 1, day=day)


def _month_start(day: date) -> datetime:
    return datetime(day.year, day.month, 1, tzinfo=IST)


def _whole(value, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number between {low:,} and {high:,}.")
    return value


def indian(number: int) -> str:
    """Group digits the way the rest of the product shows them: 2,00,000."""
    head, tail = str(number)[:-3], str(number)[-3:]
    return re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail if head else tail


def plans(conn) -> dict[str, dict]:
    from .cache import CACHE
    from .db import db_cache_stamp
    ver = CACHE.version("platform")
    cache_key = f"billing:plans:v{ver}:{db_cache_stamp(conn)}"
    cached = CACHE.get_json(cache_key)
    if cached is not None:
        return cached
    data = {row["id"]: dict(row) for row in conn.execute("SELECT * FROM plans ORDER BY sort_order")}
    CACHE.set_json(cache_key, data, ttl_seconds=120)
    return data


def rules(conn) -> dict:
    from .cache import CACHE
    from .db import db_cache_stamp
    ver = CACHE.version("platform")
    cache_key = f"billing:rules:v{ver}:{db_cache_stamp(conn)}"
    cached = CACHE.get_json(cache_key)
    if cached is not None:
        return cached
    row = dict(conn.execute("SELECT * FROM billing_rules WHERE id = 1").fetchone())
    row.pop("id")
    row["signups_open"] = bool(row["signups_open"])
    CACHE.set_json(cache_key, row, ttl_seconds=120)
    return row


def start_trial(conn, shop_id: str) -> None:
    from .cache import invalidate_shop
    now = datetime.now(timezone.utc)
    conn.execute("INSERT INTO shop_billing(shop_id, trial_started_at, trial_ends_at) VALUES (?, ?, ?) "
                 "ON CONFLICT(shop_id) DO UPDATE SET trial_started_at = excluded.trial_started_at, trial_ends_at = excluded.trial_ends_at",
                 (shop_id, _iso(now), _iso(now + timedelta(days=rules(conn)["trial_days"]))))
    invalidate_shop(shop_id)


def count_pages(snapshot: dict) -> int:
    """Printed sides of paper, copies included. Quotes made before layouts existed lack side counts."""
    total = 0
    for item in snapshot.get("items", []):
        sides = item.get("printed_sides")
        total += (sides if sides is not None else item.get("pages") or 0) * (item.get("copies") or 1)
    return total


def _level(measures: list[tuple[int, int]], policy: dict) -> str:
    """Whichever limit is closest decides; each measure is (used, limit)."""
    def reached(percent: int) -> bool:
        return any(used * 100 >= limit * percent for used, limit in measures)
    return "paused" if reached(policy["pause_percent"]) else "full" if reached(100) else "warning" if reached(policy["warn_percent"]) else "ok"


def _payments(conn, shop_id: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM platform_payments WHERE shop_id = ? AND voided_at IS NULL ORDER BY period_start, created_at", (shop_id,))]


def _compute_shop_window(billing, ledger: list[dict], now: datetime, catalog: dict, policy: dict, stamp: str) -> dict:
    paid = [entry for entry in ledger if entry["kind"] == "plan"]
    current = max((entry for entry in paid if entry["period_start"] <= stamp < entry["period_end"]),
                  key=lambda entry: (catalog[entry["plan_id"]]["price_paise"], entry["created_at"]), default=None)
    ended = max((entry for entry in paid if entry["period_end"] <= stamp), key=lambda entry: entry["period_end"], default=None)
    grace_end = datetime.fromisoformat(ended["period_end"]) + timedelta(days=policy["grace_days"]) if ended else None
    trial_end = billing["trial_ends_at"] if billing else None
    lapsed = None
    if current:
        # Usage restarts each month of a longer prepaid period.
        status, plan_id, ends_at = "active", current["plan_id"], current["period_end"]
        origin, step = datetime.fromisoformat(current["period_start"]), 0
        while _iso(_add_months(origin, step + 1)) <= stamp:
            step += 1
        start = _iso(_add_months(origin, step))
        end = min(_iso(_add_months(origin, step + 1)), current["period_end"])
    elif billing and trial_end > stamp:
        status, plan_id, ends_at = "trial", policy["trial_plan_id"], trial_end
        start, end = billing["trial_started_at"], trial_end
    elif grace_end and now < grace_end:
        status, plan_id, ends_at = "due", ended["plan_id"], _iso(grace_end)
        start, end = ended["period_end"], _iso(grace_end)
    else:
        status, plan_id, ends_at = "free", "free", None
        month = _month_start(now.astimezone(IST).date())
        # A paid plan or trial that ended this month does not eat into the free orders.
        start = max([_iso(month), *([trial_end] if trial_end else []), *([_iso(grace_end)] if grace_end else [])])
        end = _iso(_add_months(month, 1))
        lapsed = ended["plan_id"] if ended else None
    extras = [entry for entry in ledger if entry["kind"] == "extra" and entry["period_start"] <= stamp < entry["period_end"]]
    extra_orders, extra_pages = (sum(entry[name] for entry in extras) for name in ("orders", "pages"))
    upcoming = min((entry for entry in paid if entry["period_start"] > stamp), key=lambda entry: entry["period_start"], default=None)
    return {
        "status": status, "plan_id": plan_id, "ends_at": ends_at,
        "start": start, "end": end, "lapsed": lapsed,
        "extra_orders": extra_orders, "extra_pages": extra_pages,
        "upcoming": upcoming,
    }


def _build_shop_state(billing, window: dict, orders: int, pages: int, catalog: dict, policy: dict) -> dict:
    plan_id = window["plan_id"]
    order_limit = catalog[plan_id]["monthly_orders"] + window["extra_orders"]
    page_limit = catalog[plan_id]["monthly_pages"] + window["extra_pages"]
    measures = [(orders, order_limit), (pages, page_limit)]
    upcoming = window["upcoming"]
    return {
        "status": window["status"], "plan_id": plan_id, "plan_name": catalog[plan_id]["name"], "ends_at": window["ends_at"],
        "period_start": window["start"], "resets_at": window["end"], "orders": orders, "order_limit": order_limit,
        "pages": pages, "page_limit": page_limit, "extra_orders": window["extra_orders"], "extra_pages": window["extra_pages"],
        "order_percent": orders * 100 // order_limit, "page_percent": pages * 100 // page_limit,
        "level": _level(measures, policy),
        "next_plan_id": upcoming["plan_id"] if upcoming else None, "next_starts_at": upcoming["period_start"] if upcoming else None,
        "lapsed_plan_id": window["lapsed"],
        "requested_plan_id": billing["requested_plan_id"] if billing else None,
        "requested_at": billing["requested_at"] if billing else None,
    }


def shop_state(conn, shop_id: str, now: datetime | None = None, catalog: dict | None = None,
               policy: dict | None = None) -> dict:
    """Current plan, billing window and usage for one shop."""
    now = now or datetime.now(timezone.utc)
    catalog, policy, stamp = catalog or plans(conn), policy or rules(conn), _iso(now)
    billing = conn.execute("SELECT * FROM shop_billing WHERE shop_id = ?", (shop_id,)).fetchone()
    ledger = _payments(conn, shop_id)
    window = _compute_shop_window(billing, ledger, now, catalog, policy, stamp)
    orders, pages = conn.execute(
        "SELECT count(*), coalesce(sum(u.pages), 0) FROM order_usage u JOIN orders o ON o.id = u.order_id "
        "WHERE u.shop_id = ? AND u.counted_at >= ? AND u.counted_at < ? AND o.status != 'cancelled'",
        (shop_id, window["start"], window["end"])).fetchone()
    return _build_shop_state(billing, window, orders, pages, catalog, policy)


def accepting_orders(conn, shop_id: str) -> bool:
    """New orders need an approved shop that is within its plan."""
    approved = conn.execute("SELECT approved_at FROM shops WHERE id = ?", (shop_id,)).fetchone()[0]
    return bool(approved) and shop_state(conn, shop_id)["level"] != "paused"


def record_order_usage(conn, shop_id: str, order_id: str) -> None:
    """Count an order against the plan once, inside the transaction that marks it paid."""
    from .cache import invalidate_shop
    policy = rules(conn)
    snapshot = json.loads(conn.execute("SELECT pricing_snapshot_json FROM orders WHERE shop_id = ? AND id = ?",
                                       (shop_id, order_id)).fetchone()[0])
    pages = count_pages(snapshot)
    if not conn.execute("INSERT OR IGNORE INTO order_usage(order_id, shop_id, pages, counted_at) VALUES (?, ?, ?, ?)",
                        (order_id, shop_id, pages, now_iso())).rowcount:
        return
    invalidate_shop(shop_id)
    usage = shop_state(conn, shop_id, policy=policy)
    before = _level([(usage["orders"] - 1, usage["order_limit"]), (usage["pages"] - pages, usage["page_limit"])], policy)
    levels = ("ok", "warning", "full", "paused")
    if levels.index(usage["level"]) <= levels.index(before):
        return
    title, advice = {
        "warning": ("You are close to your plan limit", "Open Plan & usage to see your options."),
        "full": ("You reached your plan limit", f"New orders pause at {policy['pause_percent']}% of either limit. Open Plan & usage to upgrade."),
        "paused": ("New orders are paused", "Open Plan & usage to upgrade or add extra orders. Existing orders are not affected."),
    }[usage["level"]]
    notify(conn, shop_id, "owner", title, f"You have used {indian(usage['orders'])} of {indian(usage['order_limit'])} orders and "
           f"{indian(usage['pages'])} of {indian(usage['page_limit'])} pages. {advice}")


@atomic_operation
def request_plan(conn, shop_id: str, plan_id: str, actor_id: str) -> None:
    from .cache import invalidate_shop
    plan = plans(conn).get(plan_id) if isinstance(plan_id, str) else None
    if plan_id != "extra" and (not plan or not plan["price_paise"]):
        raise ValueError("Choose a paid plan or an extra pack.")
    conn.execute("UPDATE shop_billing SET requested_plan_id = ?, requested_at = ? WHERE shop_id = ?", (plan_id, now_iso(), shop_id))
    log_action(conn, shop_id, actor_id, "billing.plan_requested", "plan", plan_id)
    invalidate_shop(shop_id)


@atomic_operation
def record_payment(conn, shop_id: str, payload: dict, actor_id: str) -> dict:
    key = payload.get("idempotency_key")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,64}", key):
        raise ValueError("The payment form expired. Close it and try again.")
    if not conn.execute("SELECT 1 FROM shops WHERE id = ?", (shop_id,)).fetchone():
        raise BillingNotFound("Shop not found.")
    kind, method = payload.get("kind"), payload.get("method")
    if kind not in ("plan", "extra"):
        raise ValueError("Choose a plan payment or extra orders.")
    if method not in METHODS:
        raise ValueError("Choose how the payment was received.")
    amount = _whole(payload.get("amount_paise"), "Amount in paise", 0, MAX_AMOUNT_PAISE)
    if (method == "complimentary") != (amount == 0):
        raise ValueError("Complimentary entries must be ₹0, and every other payment must be more than ₹0.")
    reference = payload.get("reference", "")
    if not isinstance(reference, str) or len(reference.strip()) > 120:
        raise ValueError("Reference must be 120 characters or fewer.")
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    try:
        received = date.fromisoformat(payload.get("received_on") or today.isoformat())
    except (TypeError, ValueError) as error:
        raise ValueError("Enter a valid payment date.") from error
    if not date(2020, 1, 1) <= received <= today:
        raise ValueError("The payment date cannot be in the future.")
    catalog, policy = plans(conn), rules(conn)
    plan_id = months = orders = pages = None
    if kind == "plan":
        plan_id, months = payload.get("plan_id"), payload.get("months")
        plan = catalog.get(plan_id) if isinstance(plan_id, str) else None
        if not plan or not plan["price_paise"]:
            raise ValueError("Choose a paid plan.")
        if isinstance(months, bool) or months not in MONTH_CHOICES:
            raise ValueError("Choose 1, 3, 6 or 12 months.")
    else:
        orders = _whole(payload.get("quantity"), "Extra packs", 1, 100) * policy["extra_orders"]
        pages = payload["quantity"] * policy["extra_pages"]
    details = {"shop_id": shop_id, "kind": kind, "plan_id": plan_id, "months": months, "orders": orders, "pages": pages,
               "amount_paise": amount, "method": method, "reference": reference.strip(), "received_on": received.isoformat()}
    prior = conn.execute("SELECT * FROM platform_payments WHERE idempotency_key = ?", (key,)).fetchone()
    if prior:
        if any(prior[name] != value for name, value in details.items()):
            raise ValueError("This payment form was already used. Close it and start again.")
        return dict(prior)
    if kind == "plan":
        # Time already paid for (or free) on an equal or higher plan is used up
        # first; an upgrade starts at once.
        ends = [entry["period_end"] for entry in _payments(conn, shop_id) if entry["kind"] == "plan"
                and catalog[entry["plan_id"]]["price_paise"] >= plan["price_paise"]
                and datetime.fromisoformat(entry["period_end"]) + timedelta(days=policy["grace_days"]) > now]
        trial = conn.execute("SELECT trial_ends_at FROM shop_billing WHERE shop_id = ? AND trial_ends_at > ?",
                             (shop_id, _iso(now))).fetchone()
        if trial and catalog[policy["trial_plan_id"]]["price_paise"] >= plan["price_paise"]:
            ends.append(trial[0])
        begin = datetime.fromisoformat(max(ends)) if ends else now
        finish = _add_months(begin, months)
    else:
        begin, finish = now, datetime.fromisoformat(shop_state(conn, shop_id, now, catalog, policy)["resets_at"])
    row = {"id": str(uuid.uuid4()), **details, "period_start": _iso(begin), "period_end": _iso(finish),
           "idempotency_key": key, "recorded_by": actor_id, "created_at": now_iso()}
    conn.execute(f"INSERT INTO platform_payments({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    conn.execute("UPDATE shop_billing SET requested_plan_id = NULL, requested_at = NULL WHERE shop_id = ? "
                 f"AND requested_plan_id {'=' if kind == 'extra' else '!='} 'extra'", (shop_id,))
    log_action(conn, shop_id, actor_id, "billing.payment_recorded", "platform_payment", row["id"],
               {"amount_paise": amount, "kind": kind, "plan_id": plan_id})
    notify(conn, shop_id, "owner", "Plan updated" if kind == "plan" else "Extra orders added",
           f"{catalog[plan_id]['name']} is paid until {finish.astimezone(IST):%d %b %Y}." if kind == "plan"
           else f"{indian(orders)} extra orders and {indian(pages)} extra pages were added to your current period.")
    from .cache import invalidate_shop
    invalidate_shop(shop_id)
    return row


@atomic_operation
def void_payment(conn, payment_id: str, reason: str, actor_id: str) -> None:
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300:
        raise ValueError("Provide a reason between 1 and 300 characters.")
    entry = conn.execute("SELECT * FROM platform_payments WHERE id = ?", (payment_id,)).fetchone()
    if not entry:
        raise BillingNotFound("Payment not found.")
    if entry["voided_at"]:
        raise ValueError("This payment is already voided.")
    # A renewal starts where this one ends, so removing this first would leave a gap.
    if entry["kind"] == "plan" and conn.execute(
            "SELECT 1 FROM platform_payments WHERE shop_id = ? AND kind = 'plan' AND voided_at IS NULL AND period_start = ? AND id != ?",
            (entry["shop_id"], entry["period_end"], payment_id)).fetchone():
        raise ValueError("A later renewal follows this payment. Void the later one first.")
    conn.execute("UPDATE platform_payments SET voided_at = ?, void_reason = ? WHERE id = ?", (now_iso(), reason.strip(), payment_id))
    log_action(conn, entry["shop_id"], actor_id, "billing.payment_voided", "platform_payment", payment_id,
               {"reason": reason.strip(), "amount_paise": entry["amount_paise"]})
    from .cache import invalidate_shop
    invalidate_shop(entry["shop_id"])


@atomic_operation
def update_plan(conn, plan_id: str, payload: dict, actor_id: str) -> None:
    plan = plans(conn).get(plan_id)
    if not plan:
        raise BillingNotFound("Plan not found.")
    price = _whole(payload.get("price_paise"), "Price in paise", 0, MAX_AMOUNT_PAISE)
    orders = _whole(payload.get("monthly_orders"), "Monthly orders", 1, 10_000_000)
    pages = _whole(payload.get("monthly_pages"), "Monthly pages", 1, 1_000_000_000)
    tagline = payload.get("tagline", plan["tagline"])
    if not isinstance(tagline, str) or len(tagline.strip()) > 160:
        raise ValueError("The description must be 160 characters or fewer.")
    if (plan_id == "free") != (price == 0):
        raise ValueError("The Free plan must stay ₹0, and paid plans must cost more than ₹0.")
    conn.execute("UPDATE plans SET price_paise = ?, monthly_orders = ?, monthly_pages = ?, tagline = ? WHERE id = ?",
                 (price, orders, pages, tagline.strip(), plan_id))
    log_action(conn, None, actor_id, "billing.plan_changed", "plan", plan_id,
               {"from": [plan["price_paise"], plan["monthly_orders"], plan["monthly_pages"]], "to": [price, orders, pages]})
    from .cache import invalidate_platform
    invalidate_platform()


@atomic_operation
def update_rules(conn, payload: dict, actor_id: str) -> None:
    values = {name: _whole(payload.get(name), name.replace("_", " ").capitalize(), *limits) for name, limits in RULE_LIMITS.items()}
    text = payload.get("payment_instructions", "")
    if not isinstance(text, str) or len(text.strip()) > 500:
        raise ValueError("Payment instructions must be 500 characters or fewer.")
    values["payment_instructions"] = text.strip()
    current = rules(conn)
    values["upi_id"] = clean_upi_id(payload.get("upi_id", current["upi_id"]))
    signups = payload.get("signups_open", current["signups_open"])
    if not isinstance(signups, bool):
        raise ValueError("Choose whether new shops can sign up.")
    values["signups_open"] = int(signups)
    conn.execute(f"UPDATE billing_rules SET {', '.join(name + ' = ?' for name in values)} WHERE id = 1", tuple(values.values()))
    log_action(conn, None, actor_id, "billing.rules_changed", "billing_rules", "1", values)
    from .cache import invalidate_platform
    invalidate_platform()


def _paying_entry(entries: list[dict], stamp: str) -> dict | None:
    """The paid plan counted as recurring income at a moment; one paid early counts from payment."""
    live = [entry for entry in entries if entry["amount_paise"] and entry["period_end"] > stamp
            and (entry["period_start"] <= stamp or entry["created_at"] <= stamp)]
    started = [entry for entry in live if entry["period_start"] <= stamp]
    if started:
        return max(started, key=lambda entry: (entry["amount_paise"] / entry["months"], entry["created_at"]))
    return min(live, key=lambda entry: entry["period_start"], default=None)


def platform_overview(conn, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    catalog, policy, stamp = plans(conn), rules(conn), _iso(now)
    shops = conn.execute("SELECT id, name, created_at, approved_at FROM shops").fetchall()
    billings = {row["shop_id"]: row for row in conn.execute("SELECT * FROM shop_billing")}
    ledger = [dict(row) for row in conn.execute(
        "SELECT p.*, s.name AS shop_name FROM platform_payments p JOIN shops s ON s.id = p.shop_id ORDER BY p.received_on DESC, p.created_at DESC")]
    valid = [entry for entry in ledger if not entry["voided_at"]]
    by_shop: dict[str, list] = {}
    ledger_by_shop: dict[str, list] = {}
    for entry in valid:
        if entry["kind"] == "plan":
            by_shop.setdefault(entry["shop_id"], []).append(entry)
    for entry in sorted(valid, key=lambda item: (item["period_start"], item["created_at"])):
        ledger_by_shop.setdefault(entry["shop_id"], []).append(entry)

    def recurring(at: str) -> dict[str, dict]:
        found = {shop_id: _paying_entry(entries, at) for shop_id, entries in by_shop.items()}
        return {shop_id: entry for shop_id, entry in found.items() if entry}

    def monthly_value(entries) -> int:
        return sum(round(entry["amount_paise"] / entry["months"]) for entry in entries)

    this_month = _month_start(now.astimezone(IST).date())
    months = []
    for offset in range(-11, 1):
        start, end = _add_months(this_month, offset), _add_months(this_month, offset + 1)
        label = f"{start:%Y-%m}"
        received = [entry for entry in valid if entry["received_on"][:7] == label]
        paying = recurring(stamp if offset == 0 else _iso(end - timedelta(seconds=1)))
        months.append({
            "month": label, "mrr_paise": monthly_value(paying.values()), "paying_shops": len(paying),
            "plans_paise": sum(entry["amount_paise"] for entry in received if entry["kind"] == "plan"),
            "extras_paise": sum(entry["amount_paise"] for entry in received if entry["kind"] == "extra"),
            "new_shops": sum(_iso(start) <= row["created_at"] < _iso(end) for row in shops),
        })
    paying = recurring(stamp)
    windows = {
        row["id"]: _compute_shop_window(billings.get(row["id"]), ledger_by_shop.get(row["id"], []), now, catalog, policy, stamp)
        for row in shops
    }
    usage_by_shop: dict[str, list[tuple[str, int]]] = {}
    if windows:
        min_start = min(w["start"] for w in windows.values())
        max_end = max(w["end"] for w in windows.values())
        for row in conn.execute(
            "SELECT u.shop_id, u.counted_at, u.pages FROM order_usage u JOIN orders o ON o.id = u.order_id "
            "WHERE u.counted_at >= ? AND u.counted_at < ? AND o.status != 'cancelled'",
            (min_start, max_end),
        ):
            usage_by_shop.setdefault(row["shop_id"], []).append((row["counted_at"], row["pages"]))
    states = {}
    for row in shops:
        sid = row["id"]
        w = windows[sid]
        orders_count, pages_sum = 0, 0
        for counted_at, pages in usage_by_shop.get(sid, ()):
            if w["start"] <= counted_at < w["end"]:
                orders_count += 1
                pages_sum += pages
        states[sid] = {
            **_build_shop_state(billings.get(sid), w, orders_count, pages_sum, catalog, policy),
            "mrr_paise": monthly_value([paying[sid]]) if sid in paying else 0,
        }
    mix = [{"plan_id": plan_id, "name": plan["name"],
            "shops": sum(state["plan_id"] == plan_id and state["status"] != "trial" for state in states.values()),
            "mrr_paise": monthly_value([entry for entry in paying.values() if entry["plan_id"] == plan_id])}
           for plan_id, plan in catalog.items()]
    for entry in ledger:
        entry.pop("idempotency_key")
        entry.pop("recorded_by")
    return {
        "plans": list(catalog.values()), "rules": policy, "months": months, "mix": mix, "shops": states,
        "payments": ledger[:200],
        "totals": {
            "mrr_paise": months[-1]["mrr_paise"], "paying_shops": len(paying),
            "trial_shops": sum(states[row["id"]]["status"] == "trial" and bool(row["approved_at"]) for row in shops),
            "waiting_shops": sum(not row["approved_at"] for row in shops),
            "income_month_paise": months[-1]["plans_paise"] + months[-1]["extras_paise"],
            "income_total_paise": sum(entry["amount_paise"] for entry in valid),
        },
    }


def owner_overview(conn, shop_id: str) -> dict:
    policy, catalog = rules(conn), plans(conn)
    usage = shop_state(conn, shop_id, policy=policy)
    wanted, pay = usage["requested_plan_id"], None
    if wanted and policy["upi_id"]:
        slug = conn.execute("SELECT slug FROM shops WHERE id = ?", (shop_id,)).fetchone()[0]
        price = policy["extra_price_paise"] if wanted == "extra" else catalog[wanted]["price_paise"]
        pay = payment_request(policy["upi_id"], "Blue Quire", price, f"BQ {slug[:20]}") if price else None
    return {
        "usage": usage, "plans": list(catalog.values()), "pay": pay,
        "rules": {name: policy[name] for name in ("extra_orders", "extra_pages", "extra_price_paise", "pause_percent", "payment_instructions")},
        "payments": [dict(row) for row in conn.execute(
            "SELECT id, kind, plan_id, months, orders, pages, amount_paise, method, received_on, period_start, period_end "
            "FROM platform_payments WHERE shop_id = ? AND voided_at IS NULL ORDER BY received_on DESC, created_at DESC LIMIT 50", (shop_id,))],
    }
