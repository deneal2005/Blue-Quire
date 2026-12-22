import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from smarth_xerox.accounts import setup_shop, create_shop
from smarth_xerox.db import connect, migrate
from smarth_xerox.platform import analytics


class PlatformAnalyticsTests(unittest.TestCase):
    def test_cross_shop_metrics_are_transaction_based_and_omit_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "platform.sqlite"
            migrate(path)
            with connect(path) as conn:
                a, _ = setup_shop(conn, "North", "north", "north@example.test", "north-test-password-123")
                b, _ = create_shop(conn, "South", "south", "south@example.test", "south-test-password-123", "South owner")
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                yesterday = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat(timespec="seconds")
                for i, shop, stamp in ((1,a,now),(2,b,yesterday),(3,b,now)):
                    conn.execute("""INSERT INTO orders(id,shop_id,ticket,tracking_token_hash,customer_name,customer_phone,
                      status,payment_status,payment_method,subtotal_paise,tax_paise,total_paise,pricing_snapshot_json,
                      idempotency_key,request_hash,created_at,updated_at)
                      VALUES(?,?,?,?,?,?,'confirmed','paid','counter',1000,0,1000,'{}',?,?,?,?)""",
                      (f"order{i}",shop,f"ticket{i}","private-token","Private customer","Private phone",f"idem{i}","hash",stamp,stamp))
                    conn.execute("""INSERT INTO payments(id,shop_id,order_id,provider,amount_paise,status,idempotency_key,created_at,updated_at,paid_at)
                                      VALUES(?,?,?,'counter',1000,'paid',?,?,?,?)""",
                                      (f"payment{i}",shop,f"order{i}",f"p-idem{i}",stamp,stamp,None if i==3 else stamp))
                conn.execute("""INSERT INTO refunds(id,shop_id,payment_id,amount_paise,status,created_at,processed_at)
                                 VALUES('refund',?,'payment1',200,'completed',?,?)""",(a,now,now))
                conn.execute("""INSERT INTO print_agents(id,shop_id,name,token_hash,status,last_heartbeat_at,created_at)
                                 VALUES('device1',?,'Private printer','private-device','online',?,?)""",(a,now,now))
                conn.execute("""INSERT INTO print_agents(id,shop_id,name,token_hash,status,last_heartbeat_at,created_at)
                                 VALUES('device2',?,'Private printer','private-device2','online',?,?)""",(b,yesterday,now))
                data=analytics(conn)
                total=data["analytics"]
                self.assertEqual(total["orders"],3)
                self.assertEqual(total["today_orders"],2)
                self.assertEqual(total["gross_paise"],3000)
                self.assertEqual(total["today_collected_paise"],1000)
                self.assertEqual(total["undated_collected_paise"],1000)
                self.assertEqual(total["net_paise"],2800)
                self.assertEqual(total["agents_online"],1)
                self.assertEqual(total["needs_attention"],1)
                self.assertEqual(sum(day["orders"] for day in data["daily"]),3)
                self.assertEqual(sum(day["collected_paise"] for day in data["daily"]),2000)
                self.assertNotIn("Private customer",str(data))
                self.assertNotIn("private-device",str(data))
                self.assertNotIn("@example.test",str(data))
                conn.execute("UPDATE shops SET status='suspended' WHERE id=?",(a,))
                self.assertEqual(analytics(conn)["analytics"]["agents_online"],0)
