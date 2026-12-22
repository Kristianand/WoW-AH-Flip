import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wowah import db, strategies
from wowah.timezone import local

START = datetime(2026, 12, 1, 0, 2, tzinfo=timezone.utc)


class StrategiesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name, "t.db"))
        strategies.ensure(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def fill(self, days, price_at, listed=1000, sold=50):
        rows = []
        for h in range(days * 24):
            t = START + timedelta(hours=h)
            rows.append((t.isoformat(), 5, price_at(local(t).hour), listed, sold))
        self.conn.executemany("INSERT INTO staple_hours VALUES (?,?,?,?,?)", rows)
        return START + timedelta(hours=days * 24 - 1)

    def test_cheap_and_dear_hours(self):
        now = self.fill(8, lambda h: 90 if h == 4 else 120 if h == 20 else 100)
        r = strategies.time_of_day(self.conn, {5}, {5: "Runecloth"}, {}, START.isoformat(), {5: 500})
        self.assertEqual(r["status"], "ready")
        row = r["rows"][0]
        self.assertEqual((row["buy_hour"], row["sell_hour"]), (4, 20))
        self.assertAlmostEqual(row["spread_pct"], round(100 * (120 / 90 * 0.95 - 1), 1))
        self.assertLess(now, START + timedelta(days=9))

    def test_one_day_shows_nothing_yet(self):
        self.fill(1, lambda h: 90 if h == 4 else 100)
        r = strategies.time_of_day(self.conn, {5}, {}, {}, START.isoformat(), {5: 500})
        self.assertEqual((r["status"], r["rows"]), ("collecting", []))

    def test_low_supply(self):
        now = self.fill(2, lambda h: 100, listed=10, sold=5)      # 120 a day sold, 10 listed
        r = strategies.low_supply(self.conn, {5: "Runecloth"}, {}, now)
        self.assertEqual(r["status"], "ready")
        self.assertEqual(r["rows"][0]["item"], "Runecloth")
        self.assertAlmostEqual(r["rows"][0]["days_of_supply"], round(10 / 120, 2))

    def test_day_trade(self):
        # cheap 06-12, dear 18-21, every day; 50 sold an hour
        now = self.fill(3, lambda h: 100 if 6 <= h <= 12 else 130 if 18 <= h <= 21 else 110, sold=50)
        r = strategies.day_trade(self.conn, {5: "Runecloth"}, {}, now)
        self.assertEqual(r["status"], "early")
        row = r["rows"][0]
        self.assertEqual((row["list_at_gold"], row["units"]), (0.013, 120))        # 10% of 1,200 a day
        self.assertAlmostEqual(row["pay_max_gold"], 0.01)                         # morning price, margin kept
        self.assertGreater(row["profit_gold"], 0)

    def test_day_trade_skips_items_without_a_steady_gap(self):
        now = self.fill(3, lambda h: 100 if 6 <= h <= 12 else 112 if 18 <= h <= 21 else 105)   # 6% after cut
        self.assertEqual(strategies.day_trade(self.conn, {}, {}, now)["rows"], [])

    def test_save_staples_from_a_snapshot(self):
        from wowah.market import Book
        result = {"books": {"5": Book("5", 5, [(100, 3), (120, 2)])}, "sold": {"5": [(90, 4)]}, "ids": {"5": 5}}
        t = START + timedelta(days=30)
        self.assertEqual(strategies.save_staples(self.conn, t, result, {"5", "6"}), 2)
        rows = self.conn.execute("SELECT item_id, min_price, listed, sold_units FROM staple_hours WHERE ts = ? "
                                 "ORDER BY item_id", (t.isoformat(),)).fetchall()
        self.assertEqual(rows, [(5, 100, 5, 4), (6, None, 0, 0)])


if __name__ == "__main__":
    unittest.main()
