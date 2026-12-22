"""Public pricing page, always rendered from the plans the platform admin set."""
from __future__ import annotations

import os
import re
from html import escape

from .billing import indian, plans, rules
from .db import connect
from .legal import _EMAIL


def _rupees(paise: int) -> str:
    return f"₹{indian(paise // 100)}" + (f".{paise % 100:02}" if paise % 100 else "")


def _card(plan: dict, trial_plan: str, contact: str) -> str:
    featured = plan["id"] == trial_plan
    each = plan["price_paise"] / plan["monthly_orders"]
    value = "Free for as long as you like" if not each else f"As low as {round(each)} paise an order" if each < 100 else f"As low as {_rupees(round(each))} an order"
    return (f'<li class="plan{" plan-featured" if featured else ""}">'
            f'{"<p class=\"plan-flag\">Your free first month</p>" if featured else ""}'
            f'<h3>{escape(plan["name"])}</h3><p class="plan-tagline">{escape(plan["tagline"])}</p>'
            f'<p class="plan-price"><strong>{_rupees(plan["price_paise"])}</strong> <span>/ month</span></p><p class="plan-value">{value}</p>'
            f'<p class="plan-orders"><strong>{indian(plan["monthly_orders"])} orders</strong> a month<br><strong>{indian(plan["monthly_pages"])} pages</strong> a month</p>'
            f'<a class="button{"" if featured else " button-quiet"}" href="{contact}">Start free month</a></li>')


def render_pricing_html(template: bytes) -> bytes:
    conn = connect()
    try:
        catalog, policy = plans(conn), rules(conn)
    finally:
        conn.close()
    email = os.getenv("SMX_SUPPORT_EMAIL", "").strip()
    support = f"mailto:{escape(email, quote=True)}?subject=Blue%20Quire%20for%20my%20shop" if _EMAIL.fullmatch(email) else "/legal#support"
    contact = "/signup" if policy["signups_open"] else support
    values = {
        "PLANS": "".join(_card(plan, policy["trial_plan_id"], contact) for plan in catalog.values()),
        "CONTACT": contact,
        "TRIAL_DAYS": str(policy["trial_days"]),
        "TRIAL_PLAN": escape(catalog[policy["trial_plan_id"]]["name"]),
        "FREE_ORDERS": indian(catalog["free"]["monthly_orders"]),
        "FREE_PAGES": indian(catalog["free"]["monthly_pages"]),
        "EXTRA_PAGES": indian(policy["extra_pages"]),
        "EXTRA_ORDERS": indian(policy["extra_orders"]),
        "EXTRA_PRICE": _rupees(policy["extra_price_paise"]),
        "PAUSE": str(policy["pause_percent"]),
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda match: values[match.group(1)], template.decode("utf-8")).encode("utf-8")
