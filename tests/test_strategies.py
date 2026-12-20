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


if __name__ == "__main__":
    unittest.main()
