"""One-off repair: rebuild the price history that was lost on 31 Dec 2026.

    python tools/restore_history.py BACKUP.db LIVE.db PACK_DIR OUT.db

Starts from the last full copy (25 Dec 05:14 UTC), adds what survived in the dashboard's files of 30 Dec
(all hourly totals; hour by hour and day by day figures for the tracked items), then auctionhouse.tk.gg's history for
the other items, and finally everything the live database has collected since. Real rows are never replaced
by estimates. Which rows were rebuilt, and from what, is kept in the table `restored`.
"""

from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
HOUSE = 113


def load(folder: Path, name: str):
    return json.loads(gzip.decompress((folder / name).read_bytes()))


def utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=BERLIN).astimezone(timezone.utc)


def day_of(t: datetime) -> str:
    return t.astimezone(BERLIN).date().isoformat()


def copper(gold) -> int | None:
    return None if gold is None else round(gold * 10000)


def main(backup: str, live: str, pack: str, out: str) -> None:
    folder = Path(pack)
    shutil.copy(backup, out)
    c = sqlite3.connect(out)
    c.execute("CREATE TABLE IF NOT EXISTS restored (day TEXT, key TEXT, source TEXT, PRIMARY KEY (day, key))")
    last = datetime.fromisoformat(c.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0])
    lv = sqlite3.connect(f"file:{live}?mode=ro", uri=True)
    resumes = datetime.fromisoformat(lv.execute("SELECT MIN(ts) FROM snapshots").fetchone()[0])
    inside = lambda t: last + timedelta(minutes=30) < t < resumes - timedelta(minutes=30)  # noqa: E731

    # 1. Totals per hour, all from Blizzard.
    for r in load(folder, "rec_snapshots.json.gz"):
        t = utc(r["time"])
        if r["source"] == "blizzard" and inside(t):
            c.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,?,?,?,?,?)",
                      (t.isoformat(), HOUSE, day_of(t), r["listings"], r["units"], int(r["compared"]), r["sold_units"],
                       copper(r["sold_gold"])))
    snaps = [datetime.fromisoformat(t) for (t,) in c.execute("SELECT ts FROM snapshots ORDER BY ts")]
    per_day = defaultdict(int)
    for t in snaps:
        per_day[day_of(t)] += 1
    first_day, end_day = day_of(last), day_of(resumes)   # end_day is the live database's own first day
    days = [d for d in sorted(per_day) if first_day <= d < end_day]

    def nearest(t: datetime) -> str | None:
        best = min(snaps, key=lambda s: abs(s - t))
        return best.isoformat() if abs(best - t) < timedelta(minutes=30) and inside(best) else None

    staples = {i for db in (c, lv) for (i,) in db.execute("SELECT DISTINCT item_id FROM staple_hours")}
    keep_hourly = snaps[-1] - timedelta(days=3)

    def hour(ts, key, item, floor, listed, sold, value, watch):
        if watch:
            c.execute("INSERT OR IGNORE INTO watch VALUES (?,?,?,?,?,?,?)", (ts, key, item, floor, listed, sold, value))
        if ":" not in key and item in staples:
            c.execute("INSERT OR IGNORE INTO staple_hours VALUES (?,?,?,?,?)", (ts, item, floor, listed, sold))
        if sold and datetime.fromisoformat(ts) > keep_hourly:
            c.execute("INSERT OR IGNORE INTO hourly VALUES (?,?,?,?,?,?,?)", (ts, key, item, floor, listed, sold, value))

    # A day's row, built from hourly figures: (floor, listed, sold, value) per hour.
    def whole_day(day, key, item, hours, source, sold=None, value=None):
        seen = [h for h in hours if h[0]]
        floors = sum(h[0] for h in seen)
        sold = sum(h[2] for h in hours) if sold is None else sold
        value = sum(h[3] for h in hours) if value is None else value
        if sold:
            save_day(day, key, item, len(seen), floors, sum(h[1] for h in hours), sold, value, source)

    def save_day(day, key, item, n, floors, listed, sold, value, source):
        old = c.execute("SELECT sold_units FROM daily WHERE day = ? AND key = ?", (day, key)).fetchone()
        if old and old[0] >= sold:   # the 25th is partly in the backup: keep it if it already saw more
            return
        c.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?,?,?,?)",
                  (day, key, item, n, floors, floors, listed, sold, value))
        c.execute("INSERT OR IGNORE INTO restored VALUES (?,?,?)", (day, key, source))

    # 2. Tracked items, from our own dashboard files.
    by_day = defaultdict(list)
    for (ts, key, floor, listed, sold, value) in c.execute(
            "SELECT ts, key, min_price, listed, sold_units, sold_value FROM watch WHERE ts >= ?",
            ((last - timedelta(days=1)).isoformat(),)).fetchall():
        by_day[day_of(datetime.fromisoformat(ts)), key].append((floor, listed, sold, value))
    for r in load(folder, "rec_item_history.json.gz"):
        t = utc(r["time"])
        ts = nearest(t) if r["source"] == "blizzard" and inside(t) else None
        if ts:
            floor, sold = copper(r["floor_gold"]), r["sold"] or 0
            value = sold * (copper(r["avg_sale_gold"]) or floor or 0)
            hour(ts, r["key"], int(r["key"].partition(":")[0]), floor, r["listed"] or 0, sold, value, True)
            by_day[day_of(t), r["key"]].append((floor, r["listed"] or 0, sold, value))
    for r in load(folder, "rec_item_daily.json.gz"):
        if r["day"] in days and r["sold_units"]:
            hours = by_day.get((r["day"], r["key"])) or [(copper(r["avg_floor_gold"]), 0, 0, 0)]
            whole_day(r["day"], r["key"], int(r["key"].partition(":")[0]), hours, "dashboard", r["sold_units"],
                      r["sold_units"] * (copper(r["avg_sale_gold"] or r["avg_floor_gold"]) or 0))
    done = {k for (k,) in c.execute("SELECT DISTINCT key FROM restored")}

    # 3. Other items: tk.gg, hour by hour for the staples, day by day for the rest.
    hourly = load(folder, "tk_hours.json.gz")
    for item, d in hourly.items():
        if item in done:
            continue
        s, grouped = d["series"], defaultdict(list)
        for ms, floor, listed, sold, value in zip(s["t"], s["ask"], s["listed"], s["sold"], s["value"]):
            t = datetime.fromtimestamp(ms / 1000, timezone.utc)
            ts = nearest(t) if inside(t) else None
            if ts:
                hour(ts, item, int(item), floor, listed or 0, sold or 0, value or 0, False)
                grouped[day_of(t)].append((floor, listed or 0, sold or 0, value or 0))
        for day, hours in grouped.items():
            if day in days:
                whole_day(day, item, int(item), hours, "tk.gg")
    for item, rows in load(folder, "tk_days.json.gz").items():
        if item in done or item in hourly:
            continue
        for ms, close, paid, vol in rows:
            day = datetime.fromtimestamp(ms / 1000, timezone.utc).date().isoformat()
            if day in days and vol and close:
                save_day(day, item, int(item), per_day[day], close * per_day[day], 0, vol, vol * (paid or close), "tk.gg")

    # 4. Everything collected since, exactly as it is.
    for (table,) in lv.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        cols = [r[1] for r in lv.execute(f"PRAGMA table_info({table})")]
        rows = lv.execute(f"SELECT * FROM {table}").fetchall()
        c.executemany(f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", rows)
    c.commit()

    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        sys.exit("the merged database is damaged")
    for src in (sqlite3.connect(f"file:{backup}?mode=ro", uri=True), lv):   # nothing real may be missing
        have = {t for (t,) in c.execute("SELECT ts FROM snapshots")}
        if missing := {t for (t,) in src.execute("SELECT ts FROM snapshots")} - have:
            sys.exit(f"snapshots missing after the merge: {sorted(missing)[:5]}")
    c.execute("VACUUM")
    print("snapshots:", *c.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM snapshots").fetchone())
    for row in c.execute("SELECT day, COUNT(*), SUM(sold_units), (SELECT COUNT(*) FROM snapshots s WHERE s.day = d.day), "
                         "(SELECT COUNT(*) FROM restored r WHERE r.day = d.day) FROM daily d GROUP BY day"):
        print("day %s: %d items, %d sold, %d hours, %d items rebuilt" % row)


if __name__ == "__main__":
    main(*sys.argv[1:5])
