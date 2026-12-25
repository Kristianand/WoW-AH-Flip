import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wowah import db
from wowah.export import export
from wowah.market import build_books, find_snipes


def listing(aid, key, price, qty=1, time_left="LONG"):
    return {"id": aid, "key": key, "item_id": int(key.split(":")[0]), "unit_price": price,
            "quantity": qty, "time_left": time_left}


T0 = datetime(2026, 12, 19, 20, 2, tzinfo=timezone.utc)


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name, "t.db"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_sales_count_gone_and_partly_bought_listings_but_not_expiring_ones(self):
        prev = [listing(1, "5", 100), listing(2, "5", 120, 10, "VERY_LONG"),
                listing(3, "5", 90, 1, "SHORT"), listing(4, "6", 50)]
        cur = [listing(2, "5", 120, 4, "VERY_LONG"), listing(4, "6", 50)]
        self.assertEqual(dict(db.sales_between(prev, cur)), {"5": [(100, 1), (120, 6)]})

    def test_record_and_history(self):
        snap1 = [listing(1, "5", 100), listing(2, "5", 110)]
        snap2 = [listing(2, "5", 110), listing(3, "5", 105)]   # listing 1 sold at 100
        r1 = db.record(self.conn, 113, T0, snap1, None)
        self.assertFalse(r1["compared"])
        self.assertTrue(db.has_snapshot(self.conn, T0))
        r2 = db.record(self.conn, 113, T0 + timedelta(hours=1), snap2, (T0, snap1))
        self.assertEqual((r2["compared"], r2["sold_units"]), (True, 1))
        hist = db.history(self.conn, 14, now=T0 + timedelta(hours=1))
        # One unit in one compared hour: 24 a day.
        self.assertEqual(hist["5"], {"sold_per_day": 24.0, "price": 100, "days": 0.0})

    def test_a_three_hour_gap_counts_as_three_hours_of_sales(self):
        snap = [listing(1, "5", 100)]
        db.record(self.conn, 113, T0, snap, None)
        db.record(self.conn, 113, T0 + timedelta(hours=1), snap, (T0, snap))
        db.record(self.conn, 113, T0 + timedelta(hours=4), snap, (T0 + timedelta(hours=1), snap))
        self.assertEqual(db.covered_hours(self.conn, "2026-12-01"), 4.0)

    def test_days_follow_local_time(self):
        late = datetime(2026, 12, 19, 23, 30, tzinfo=timezone.utc)   # 00:30 CET on the 20th
        self.assertEqual(db.record(self.conn, 113, late, [listing(1, "5", 100)], None)["day"], "2026-12-20")

    def test_export_writes_dashboard_files(self):
        snap1 = [listing(1, "5", 100), listing(2, "5", 110)]
        db.record(self.conn, 113, T0, snap1, None)
        db.record(self.conn, 113, T0 + timedelta(hours=1), [listing(2, "5", 110)], (T0, snap1))
        db.save_items(self.conn, {"5": {"name": "Runecloth", "quality": "COMMON"}})
        counts = export(self.conn, Path(self.tmp.name, "dash"))
        self.assertEqual(counts["snapshots"], 2)
        self.assertEqual(counts["top_sellers"], 1)

    def test_watched_items_get_every_hour_and_export_as_item_history(self):
        snap1 = [listing(1, "5", 100), listing(2, "5", 110), listing(3, "9", 40, 3)]
        snap2 = [listing(2, "5", 110), listing(3, "9", 40, 3)]          # listing 1 sold; item 9 didn't sell
        db.record(self.conn, 113, T0, snap1, None)
        r = db.record(self.conn, 113, T0 + timedelta(hours=1), snap2, (T0, snap1))
        self.assertEqual(db.watch_keys(self.conn, T0 + timedelta(hours=1)), {"5"})
        self.assertEqual(db.save_watch(self.conn, T0 + timedelta(hours=1), r, {"5", "9"}), 2)
        rows = dict((k, (p, li, s)) for k, p, li, s in self.conn.execute(
            "SELECT key, min_price, listed, sold_units FROM watch"))
        self.assertEqual(rows, {"5": (110, 1, 1), "9": (40, 3, 0)})
        db.save_items(self.conn, {"5": {"name": "Runecloth", "quality": "COMMON"}})
        folder = Path(self.tmp.name, "dash")
        counts = export(self.conn, folder)
        everything = json.loads((folder / "all_items.json").read_text())   # one row per item, for the search
        ids = [r[0] for r in self.conn.execute("SELECT DISTINCT item_id FROM daily ORDER BY item_id")]
        self.assertEqual([r["item_id"] for r in everything], ids)
        self.assertTrue(all(len(d.split(",")) == 5 for r in everything for d in r["days"].split("|")))
        self.assertEqual((counts["items"], counts["item_history"]), (1, 1))
        item = json.loads((folder / "items.json").read_text())[0]
        self.assertEqual((item["key"], item["item"], item["floor_gold"], item["listed"]), ("5", "Runecloth", 0.011, 1))

    def test_snipes_with_history_skip_slow_sellers_and_cap_units(self):
        books = build_books([listing(1, "7", 50, 10), listing(2, "7", 100, 5), listing(3, "8", 50),
                             listing(4, "8", 100, 5)])
        hist = {"7": {"sold_per_day": 2.0, "price": 95, "days": 7},
                "8": {"sold_per_day": 0.2, "price": 100, "days": 7}}
        [flip] = find_snipes(books, 113, 0.05, 0.1, 3, hist, min_sold_per_day=1, max_days_of_sales=3)
        self.assertEqual((flip.key, flip.units, flip.sell_price, flip.sold_per_day), ("7", 6, 94, 2.0))


if __name__ == "__main__":
    unittest.main()
