import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from wowah import db
from wowah.cli import fetch_new_snapshot
from wowah.export import export

T0 = datetime(2026, 12, 20, 10, 2, 30, tzinfo=timezone.utc)


def listing(aid, key, price, qty=1):
    return {"id": aid, "key": key, "item_id": int(key.split(":")[0]), "unit_price": price, "quantity": qty,
            "time_left": "LONG"}


class FakeApi:
    def __init__(self, updates):
        self.updates, self.calls = list(updates), 0

    def auction_house_snapshot(self, house, ruleset):
        self.calls += 1
        return [listing(1, "5", 100)], self.updates[min(self.calls, len(self.updates)) - 1]


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name, "t.db"))
        self.args = SimpleNamespace(house=113, ruleset=1, wait_new=15)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_early_run_waits_for_this_hours_data(self):
        db.record(self.conn, 113, T0, [listing(1, "5", 100)], None)
        api, slept = FakeApi([T0, T0, T0 + timedelta(hours=1)]), []
        _, updated = fetch_new_snapshot(api, self.args, self.conn, now=T0 + timedelta(minutes=60), sleep=slept.append)
        self.assertEqual((updated, api.calls, len(slept)), (T0 + timedelta(hours=1), 3, 2))

    def test_run_after_the_hour_is_stored_returns_at_once(self):
        db.record(self.conn, 113, T0, [listing(1, "5", 100)], None)
        api, slept = FakeApi([T0]), []
        fetch_new_snapshot(api, self.args, self.conn, now=T0 + timedelta(minutes=20), sleep=slept.append)
        self.assertEqual((api.calls, slept), (1, []))

    def test_missed_hours_are_filled_from_tk_and_exported(self):
        snap1 = [listing(1, "5", 100), listing(2, "5", 110)]
        snap2 = [listing(2, "5", 110)]         # listing 1 sold
        db.record(self.conn, 113, T0, snap1, None)
        now = T0 + timedelta(hours=3)          # 11:02 and 12:02 were missed
        r = db.record(self.conn, 113, now, snap2, (T0, snap1))
        db.save_watch(self.conn, now, r, {"5"})
        floors, solds = [None] * 24, [None] * 24
        floors[21], solds[21] = 90, 4          # 11:02 (2 hours before tk's latest entry)
        floors[22], solds[22] = 95, 0          # 12:02
        tk = {5: {"hours_floor": floors, "hours_sold": solds}, 6: {"hours_floor": floors, "hours_sold": [0] * 24}}
        filled = db.fill_gaps(self.conn, now, tk, {5})
        self.assertEqual(sorted(filled), [(now - timedelta(hours=2)).isoformat(), (now - timedelta(hours=1)).isoformat()])
        self.assertEqual(db.fill_gaps(self.conn, now, tk, {5}), [])          # only once
        later = now + timedelta(seconds=7)                                    # tk.gg's next hour, a few seconds off
        self.assertEqual(db.fill_gaps(self.conn, later, {}, {5}), [])
        self.assertEqual(db.fill_gaps(self.conn, later, tk, {5}), [])
        dup = (now - timedelta(hours=1) + timedelta(seconds=7)).isoformat()   # an old duplicate is removed
        self.conn.execute("INSERT INTO gap_hours VALUES (?,?,?,?)", (dup, 1, 9, 9))
        db.fill_gaps(self.conn, later, tk, {5})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM gap_hours").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT items, sold_units, sold_value FROM gap_hours ORDER BY ts").fetchall(),
                         [(1, 4, 360), (0, 0, 0)])
        db.save_items(self.conn, {"5": {"name": "Runecloth", "quality": "COMMON"}})
        folder = Path(self.tmp.name, "dash")
        export(self.conn, folder)
        snaps = json.loads((folder / "snapshots.json").read_text())
        self.assertEqual([(s["source"], s["hours"]) for s in snaps], [("blizzard", 1.0), ("tk.gg", 1.0),
                                                                     ("tk.gg", 1.0), ("blizzard", 3.0)])
        hist = json.loads((folder / "item_history.json").read_text())
        self.assertEqual([(h["source"], h["floor_gold"], h["sold"]) for h in hist],
                         [("tk.gg", 0.009, 4), ("tk.gg", 0.0095, 0), ("blizzard", 0.011, 1)])


if __name__ == "__main__":
    unittest.main()
