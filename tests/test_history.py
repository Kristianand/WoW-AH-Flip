import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wowah import history
from wowah.market import build_books, find_snipes


def listing(aid, key, price, qty=1, time_left="LONG"):
    return {"id": aid, "key": key, "item_id": int(key.split(":")[0]), "unit_price": price,
            "quantity": qty, "time_left": time_left}


T0 = datetime(2026, 12, 19, 22, 2, tzinfo=timezone.utc)


class HistoryTest(unittest.TestCase):
    def test_sales_count_gone_and_partly_bought_listings_but_not_expiring_ones(self):
        prev = [listing(1, "5", 100), listing(2, "5", 120, 10, "VERY_LONG"),
                listing(3, "5", 90, 1, "SHORT"), listing(4, "6", 50)]
        cur = [listing(2, "5", 120, 4, "VERY_LONG"), listing(4, "6", 50)]
        self.assertEqual(dict(history.sales_between(prev, cur)), {"5": [(100, 1), (120, 6)]})

    def test_collect_rolls_up_days_and_load_summarises(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, hist_dir = Path(tmp, "state"), Path(tmp, "history")
            snap1 = [listing(1, "5", 100), listing(2, "5", 110)]
            snap2 = [listing(2, "5", 110), listing(3, "5", 105)]      # listing 1 sold at 100
            snap3 = [listing(3, "5", 105)]                            # next day: listing 2 sold at 110
            history.collect(snap1, T0, state, hist_dir)
            self.assertIn("no new data", history.collect(snap1, T0, state, hist_dir))
            history.collect(snap2, T0 + timedelta(hours=1), state, hist_dir)
            note = history.collect(snap3, T0 + timedelta(hours=2), state, hist_dir)
            self.assertIn("finished 2026-12-19", note)

            files = sorted(hist_dir.glob("*.csv.gz"))
            self.assertEqual([f.name for f in files], ["2026-12-19.csv.gz"])
            summary = history.load(14, hist_dir)
            self.assertEqual(summary["5"], {"sold_per_day": 1.0, "price": 100, "days": 1})

    def test_snipes_with_history_skip_slow_sellers_and_cap_units(self):
        books = build_books([listing(1, "7", 50, 10), listing(2, "7", 100, 5), listing(3, "8", 50),
                             listing(4, "8", 100, 5)])
        hist = {"7": {"sold_per_day": 2.0, "price": 95, "days": 7},
                "8": {"sold_per_day": 0.2, "price": 100, "days": 7}}
        [flip] = find_snipes(books, 113, 0.05, 0.1, 3, hist, min_sold_per_day=1, max_days_of_sales=3)
        self.assertEqual((flip.key, flip.units, flip.sell_price, flip.sold_per_day), ("7", 6, 94, 2.0))


if __name__ == "__main__":
    unittest.main()
