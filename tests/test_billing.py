import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from smarth_xerox import billing
from smarth_xerox.accounts import create_shop, create_super_admin, setup_shop
from smarth_xerox.db import connect, migrate
from smarth_xerox.payments import mark_counter_paid
from smarth_xerox.pricing_page import render_pricing_html

UTC = timezone.utc


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "billing.sqlite"
        migrate(self.path)
        self.conn = connect(self.path)
        self.shop, self.owner = setup_shop(self.conn, "North", "north", "north@example.test", "north-test-password-123")
        self.admin = create_super_admin(self.conn, "admin@example.test", "Admin", "admin-test-password-123")
        self.serial = 0

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def end_trial(self, days_ago=40, shop=None):
        start = datetime.now(UTC) - timedelta(days=days_ago + 30)
        self.conn.execute("UPDATE shop_billing SET trial_started_at = ?, trial_ends_at = ? WHERE shop_id = ?",
                          (billing._iso(start), billing._iso(start + timedelta(days=30)), shop or self.shop))

    def pay(self, shop=None, **values):
        self.serial += 1
        payload = {"kind": "plan", "plan_id": "starter", "months": 1, "amount_paise": 19900, "method": "upi",
                   "idempotency_key": f"billing-key-{self.serial}", **values}
        return billing.record_payment(self.conn, shop or self.shop, payload, self.admin)

    def order(self, sides=10, copies=1, paid=True, shop=None):
        self.serial += 1
        order_id, stamp = f"order-{self.serial}", billing.now_iso()
        shop = shop or self.shop
        self.conn.execute(
            "INSERT INTO orders(id,shop_id,ticket,tracking_token_hash,status,payment_status,payment_method,subtotal_paise,"
            "tax_paise,total_paise,pricing_snapshot_json,idempotency_key,request_hash,created_at,updated_at) "
            "VALUES(?,?,?,'t','awaiting_payment','pending','counter',1000,0,1000,?,?,'h',?,?)",
            (order_id, shop, order_id, json.dumps({"items": [{"printed_sides": sides, "copies": copies}]}), order_id, stamp, stamp))
        self.conn.execute("INSERT INTO payments(id,shop_id,order_id,provider,amount_paise,status,idempotency_key,created_at,updated_at) "
                          "VALUES(?,?,?,'counter',1000,'pending',?,?,?)", (order_id, shop, order_id, order_id, stamp, stamp))
        if paid:
            mark_counter_paid(self.conn, shop, order_id, self.owner)
        return order_id

    def state(self, at=None):
        return billing.shop_state(self.conn, self.shop, at)

    def orders(self, count, sides=10):
        for _ in range(count):
            self.order(sides=sides)

    def test_pages_are_printed_sides_including_copies(self):
        self.assertEqual(billing.count_pages({"items": [{"printed_sides": 50, "copies": 10}, {"pages": 3, "copies": 2}]}), 506)

    def test_first_month_has_growth_limits_then_becomes_free(self):
        state = self.state()
        self.assertEqual((state["status"], state["plan_id"], state["order_limit"], state["page_limit"]), ("trial", "growth", 1500, 75000))
        after = self.state(datetime.now(UTC) + timedelta(days=31))
        self.assertEqual((after["status"], after["plan_id"], after["order_limit"], after["page_limit"], after["orders"]), ("free", "free", 50, 2500, 0))

    def test_only_paid_uncancelled_orders_count_once(self):
        self.order(paid=False)
        self.assertEqual(self.state()["orders"], 0)
        order_id = self.order(sides=60, copies=2)
        mark_counter_paid(self.conn, self.shop, order_id, self.owner)
        billing.record_order_usage(self.conn, self.shop, order_id)
        self.assertEqual((self.state()["orders"], self.state()["pages"]), (1, 120))
        self.conn.execute("UPDATE orders SET status='cancelled' WHERE id=?", (order_id,))
        self.assertEqual(self.state()["orders"], 0)

    def test_new_orders_pause_at_110_percent_and_extra_orders_reopen(self):
        self.end_trial()
        self.orders(54)
        self.assertEqual((self.state()["level"], billing.accepting_orders(self.conn, self.shop)), ("full", True))
        self.order()
        self.assertEqual((self.state()["orders"], self.state()["level"]), (55, "paused"))
        self.assertFalse(billing.accepting_orders(self.conn, self.shop))
        # An order already placed can still be paid for while paused.
        self.order()
        titles = [row[0] for row in self.conn.execute("SELECT title FROM notifications WHERE audience='owner'")]
        for title in ("New orders are paused", "You reached your plan limit", "You are close to your plan limit"):
            self.assertEqual(titles.count(title), 1)
        self.pay(kind="extra", quantity=1, amount_paise=4900)
        state = self.state()
        self.assertEqual((state["order_limit"], state["page_limit"], state["level"]), (150, 7500, "ok"))

    def test_the_page_limit_applies_even_when_few_orders_are_used(self):
        self.end_trial()
        for sides, level in ((1999, "ok"), (1, "warning"), (500, "full"), (249, "full"), (1, "paused")):
            self.order(sides=sides)
            self.assertEqual(self.state()["level"], level)
        self.assertEqual((self.state()["orders"], self.state()["pages"]), (5, 2750))
        self.assertFalse(billing.accepting_orders(self.conn, self.shop))

    def test_upgrade_starts_now_and_renewal_follows_the_current_period(self):
        self.end_trial()
        self.orders(3)
        # Orders counted before the plan started belong to the earlier period.
        self.conn.execute("UPDATE order_usage SET counted_at = ?", (billing._iso(datetime.now(UTC) - timedelta(hours=1)),))
        first = self.pay()
        self.assertEqual((self.state()["status"], self.state()["order_limit"], self.state()["orders"]), ("active", 500, 0))
        renewal = self.pay()
        self.assertEqual(renewal["period_start"], first["period_end"])
        upgrade = self.pay(plan_id="growth", amount_paise=49900)
        self.assertLess(upgrade["period_start"], first["period_end"])
        self.assertEqual(self.state()["plan_id"], "growth")

    def test_paying_during_the_free_month_does_not_shorten_it(self):
        trial_end = self.state()["ends_at"]
        self.assertEqual(self.pay()["period_start"], trial_end)
        self.assertEqual(self.state()["status"], "trial")
        self.assertEqual(self.state()["next_plan_id"], "starter")
        self.assertEqual(billing.platform_overview(self.conn)["totals"]["mrr_paise"], 19900)

    def test_unpaid_renewal_keeps_the_plan_for_the_grace_days_only(self):
        self.end_trial()
        end = datetime.fromisoformat(self.pay()["period_end"])
        self.assertEqual(self.state(end + timedelta(days=4))["status"], "due")
        self.assertEqual(self.state(end + timedelta(days=4))["order_limit"], 500)
        lapsed = self.state(end + timedelta(days=6))
        self.assertEqual((lapsed["status"], lapsed["lapsed_plan_id"], lapsed["order_limit"]), ("free", "starter", 50))

    def test_long_prepayment_resets_usage_monthly_and_is_spread_in_mrr(self):
        self.end_trial()
        self.pay(months=12, amount_paise=199000)
        self.order()
        self.assertEqual(self.state()["orders"], 1)
        later = self.state(datetime.now(UTC) + timedelta(days=35))
        self.assertEqual((later["status"], later["orders"], later["order_limit"]), ("active", 0, 500))
        overview = billing.platform_overview(self.conn)
        self.assertEqual(overview["totals"]["mrr_paise"], round(199000 / 12))
        self.assertEqual(overview["totals"]["income_month_paise"], 199000)

    def test_void_reverses_income_and_plan_but_keeps_the_record(self):
        self.end_trial()
        first, second = self.pay(), self.pay()
        with self.assertRaisesRegex(ValueError, "later one first"):
            billing.void_payment(self.conn, first["id"], "Wrong shop", self.admin)
        billing.void_payment(self.conn, second["id"], "Entered twice", self.admin)
        billing.void_payment(self.conn, first["id"], "Wrong shop", self.admin)
        with self.assertRaises(ValueError):
            billing.void_payment(self.conn, first["id"], "Again", self.admin)
        overview = billing.platform_overview(self.conn)
        self.assertEqual((overview["totals"]["mrr_paise"], overview["totals"]["income_total_paise"]), (0, 0))
        self.assertEqual(len(overview["payments"]), 2)
        self.assertEqual(self.state()["plan_id"], "free")

    def test_complimentary_month_gives_access_without_revenue(self):
        self.end_trial()
        self.pay(method="complimentary", amount_paise=0)
        totals = billing.platform_overview(self.conn)["totals"]
        self.assertEqual((self.state()["plan_id"], totals["mrr_paise"], totals["paying_shops"]), ("starter", 0, 0))

    def test_payment_retry_is_recorded_once_and_bad_input_is_refused(self):
        self.end_trial()
        same = {"idempotency_key": "same-request-key"}
        self.assertEqual(self.pay(**same)["id"], self.pay(**same)["id"])
        with self.assertRaises(ValueError):
            self.pay(**same, amount_paise=20000)
        tomorrow = (datetime.now(billing.IST) + timedelta(days=1)).date().isoformat()
        for bad in ({"amount_paise": 0}, {"amount_paise": 199.5}, {"amount_paise": True}, {"plan_id": "free"}, {"plan_id": []},
                    {"months": 2}, {"method": "card"}, {"method": "complimentary"}, {"received_on": tomorrow},
                    {"received_on": 5}, {"kind": "extra"}, {"idempotency_key": None}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.pay(**bad)
        self.assertEqual(billing.platform_overview(self.conn)["totals"]["income_total_paise"], 19900)

    def test_income_months_and_plan_mix_add_up_across_shops(self):
        other, _ = create_shop(self.conn, "South", "south", "south@example.test", "south-test-password-123", "South owner")
        self.end_trial()
        self.end_trial(shop=other)
        self.pay()
        self.pay(shop=other, plan_id="pro", amount_paise=99900)
        self.pay(kind="extra", quantity=2, amount_paise=9800)
        data = billing.platform_overview(self.conn)
        self.assertEqual(data["totals"]["mrr_paise"], 119800)
        self.assertEqual(sum(row["mrr_paise"] for row in data["mix"]), 119800)
        self.assertEqual(sum(state["mrr_paise"] for state in data["shops"].values()), 119800)
        self.assertEqual((len(data["months"]), data["months"][-1]["plans_paise"], data["months"][-1]["extras_paise"]), (12, 119800, 9800))
        self.assertNotIn("@example.test", str(data))

    def test_extra_pack_request_is_cleared_only_by_an_extra_pack_payment(self):
        self.end_trial()
        billing.request_plan(self.conn, self.shop, "extra", self.owner)
        self.pay()
        self.assertEqual(self.state()["requested_plan_id"], "extra")
        self.pay(kind="extra", quantity=1, amount_paise=4900)
        self.assertIsNone(self.state()["requested_plan_id"])
        for bad in ("free", "missing", None, []):
            with self.subTest(bad), self.assertRaises(ValueError):
                billing.request_plan(self.conn, self.shop, bad, self.owner)

    def test_numbers_use_indian_grouping(self):
        self.assertEqual([billing.indian(n) for n in (0, 50, 999, 2500, 75000, 200000, 12345678)],
                         ["0", "50", "999", "2,500", "75,000", "2,00,000", "1,23,45,678"])

    def test_month_steps_clip_to_short_months(self):
        start = datetime(2027, 1, 31, 12, tzinfo=billing.IST)
        self.assertEqual(billing._add_months(start, 1).date().isoformat(), "2027-02-28")
        self.assertEqual(billing._add_months(start, 2).date().isoformat(), "2027-03-31")

    def test_pricing_page_follows_the_saved_plans(self):
        billing.update_plan(self.conn, "starter", {"price_paise": 24900, "monthly_orders": 600, "monthly_pages": 31000, "tagline": "Files & prices together"}, self.admin)
        with self.assertRaises(ValueError):
            billing.update_plan(self.conn, "free", {"price_paise": 100, "monthly_orders": 50, "monthly_pages": 2500}, self.admin)
        template = Path(__file__).resolve().parents[1] / "static/pricing.html"
        with patch("smarth_xerox.pricing_page.connect", lambda: connect(self.path)):
            page = render_pricing_html(template.read_bytes()).decode()
        self.assertIn("₹249", page)
        self.assertIn("600 orders", page)
        self.assertIn("31,000 pages", page)
        self.assertIn("Files &amp; prices together", page)
        self.assertIn("As low as 42 paise an order", page)
        self.assertIn("Handle the daily rush", page)
        self.assertNotIn("{{", page)

    def test_existing_shops_get_a_free_month_when_billing_is_added(self):
        old = Path(self.temp.name) / "old.sqlite"
        conn = connect(old)
        directory = Path(__file__).resolve().parents[1] / "migrations"
        conn.execute("CREATE TABLE schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        for file in sorted(directory.glob("00[1-5]*.sql")):
            conn.executescript(file.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations VALUES(?, 'then')", (file.name,))
        conn.execute("INSERT INTO shops(id, slug, name, created_at) VALUES('old','old','Old shop','2026-01-01T00:00:00+00:00')")
        migrate(old)
        state = billing.shop_state(conn, "old")
        self.assertEqual((state["status"], state["orders"]), ("trial", 0))
        conn.close()


if __name__ == "__main__":
    unittest.main()
