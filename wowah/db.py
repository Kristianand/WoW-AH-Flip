"""SQLite price database.

Every hourly snapshot of the Horde AH adds:
  snapshots  one row per snapshot: listings, units and estimated sales
  hourly     per item that likely sold in that hour: floor price, units listed, units sold, value
  daily      per item and local day: running sums of floor/market/listed and estimated sales
  flips      the top flips found in that snapshot, with names, for the dashboard
  items      item names

Sales are estimates: a listing that had LONG or VERY_LONG time left and is gone an hour later (or a
commodity listing whose quantity dropped) most likely sold, but it could also have been cancelled.
Days are in the local time zone (wowah.timezone).
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .market import build_books, market_value
from .timezone import local

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "wowah.db"

SALE_BUCKETS = {"LONG", "VERY_LONG"}
MAX_GAP = timedelta(hours=3)
KEEP_HOURLY = timedelta(days=3)
KEEP_FLIPS = timedelta(days=14)

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    ts TEXT PRIMARY KEY,          -- Blizzard's update time, UTC ISO
    house INTEGER NOT NULL,
    day TEXT NOT NULL,            -- local date
    listings INTEGER NOT NULL,
    units INTEGER NOT NULL,
    compared INTEGER NOT NULL,    -- 1 if sales were estimated against the previous snapshot
    sold_units INTEGER NOT NULL,
    sold_value INTEGER NOT NULL   -- copper
);
CREATE TABLE IF NOT EXISTS hourly (
    ts TEXT NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL,
    min_price INTEGER, listed INTEGER NOT NULL, sold_units INTEGER NOT NULL, sold_value INTEGER NOT NULL,
    PRIMARY KEY (ts, key)
);
CREATE TABLE IF NOT EXISTS daily (
    day TEXT NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL,
    snapshots INTEGER NOT NULL, sum_min INTEGER NOT NULL, sum_market INTEGER NOT NULL,
    sum_listed INTEGER NOT NULL, sold_units INTEGER NOT NULL, sold_value INTEGER NOT NULL,
    PRIMARY KEY (day, key)
);
CREATE TABLE IF NOT EXISTS flips (
    ts TEXT NOT NULL, rank INTEGER NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL, name TEXT,
    units INTEGER, cost INTEGER, sell_price INTEGER, profit INTEGER, roi REAL, listed INTEGER,
    sold_per_day REAL, usual_price INTEGER,
    PRIMARY KEY (ts, rank)
);
CREATE TABLE IF NOT EXISTS items (item_id INTEGER PRIMARY KEY, name TEXT, quality TEXT);
CREATE INDEX IF NOT EXISTS hourly_key ON hourly (key, ts);
CREATE INDEX IF NOT EXISTS daily_key ON daily (key, day);
"""


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def sales_between(previous: list[dict], current: list[dict]) -> dict[str, list[tuple[int, int]]]:
    """Units that most likely sold between two snapshots, as {key: [(unit_price, units), ...]}."""
    now = {a["id"]: a["quantity"] for a in current}
    sold: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for a in previous:
        if a.get("time_left") not in SALE_BUCKETS:
            continue
        gone = a["quantity"] - now.get(a["id"], 0)
        if gone > 0:
            sold[a["key"]].append((a["unit_price"], gone))
    return sold


def has_snapshot(conn: sqlite3.Connection, updated: datetime) -> bool:
    return conn.execute("SELECT 1 FROM snapshots WHERE ts = ?", (updated.isoformat(),)).fetchone() is not None


def record(conn: sqlite3.Connection, house: int, updated: datetime, listings: list[dict],
           previous: tuple[datetime, list[dict]] | None) -> dict:
    """Add one snapshot. previous is (time, listings) of the snapshot before, if known."""
    ts = updated.isoformat()
    day = local(updated).date().isoformat()
    sold: dict[str, list[tuple[int, int]]] = {}
    compared = bool(previous and timedelta(0) < updated - previous[0] <= MAX_GAP)
    if compared:
        sold = sales_between(previous[1], listings)
    books = build_books(listings)
    ids = {a["key"]: a["item_id"] for a in listings}
    if previous:
        ids.update({a["key"]: a["item_id"] for a in previous[1] if a["key"] not in ids})

    sold_units = sum(q for s in sold.values() for _, q in s)
    sold_value = sum(p * q for s in sold.values() for p, q in s)
    with conn:
        conn.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?)",
                     (ts, house, day, len(listings), sum(a["quantity"] for a in listings), int(compared),
                      sold_units, sold_value))
        conn.executemany(
            "INSERT INTO hourly VALUES (?,?,?,?,?,?,?)",
            [(ts, key, ids[key], books[key].floor if key in books else None,
              books[key].quantity if key in books else 0,
              sum(q for _, q in s), sum(p * q for p, q in s)) for key, s in sold.items()])
        rows = {}
        for key, book in books.items():
            rows[key] = [book.item_id, 1, book.floor, market_value(book.levels), book.quantity, 0, 0]
        for key, s in sold.items():
            r = rows.setdefault(key, [ids[key], 0, 0, 0, 0, 0, 0])
            r[5] += sum(q for _, q in s)
            r[6] += sum(p * q for p, q in s)
        conn.executemany(
            """INSERT INTO daily VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT (day, key) DO UPDATE SET snapshots = snapshots + excluded.snapshots,
                 sum_min = sum_min + excluded.sum_min, sum_market = sum_market + excluded.sum_market,
                 sum_listed = sum_listed + excluded.sum_listed, sold_units = sold_units + excluded.sold_units,
                 sold_value = sold_value + excluded.sold_value""",
            [(day, key, *r) for key, r in rows.items()])
        prune(conn, updated, day)
    return {"day": day, "compared": compared, "sold_units": sold_units, "items_sold": len(sold)}


def prune(conn: sqlite3.Connection, now: datetime, today: str) -> None:
    """Keep the database small: hourly rows for 3 days, flips for 14, daily rows only for items that sold."""
    conn.execute("DELETE FROM hourly WHERE ts < ?", ((now - KEEP_HOURLY).isoformat(),))
    conn.execute("DELETE FROM flips WHERE ts < ?", ((now - KEEP_FLIPS).isoformat(),))
    conn.execute("DELETE FROM daily WHERE day < ? AND sold_units = 0", (today,))


def save_flips(conn: sqlite3.Connection, updated: datetime, flips, item_names: dict[int, str]) -> None:
    ts = updated.isoformat()
    with conn:
        conn.execute("DELETE FROM flips WHERE ts = ?", (ts,))
        conn.executemany("INSERT INTO flips VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (ts, n, f.key, f.item_id, item_names.get(f.item_id), f.units, f.cost, f.sell_price, f.profit,
             round(f.roi, 4), f.dest_supply, f.sold_per_day, f.usual_price) for n, f in enumerate(flips, 1)])


def save_items(conn: sqlite3.Connection, info: dict[str, dict]) -> None:
    with conn:
        conn.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?)",
                         [(int(k), v.get("name"), v.get("quality")) for k, v in info.items()])


def history(conn: sqlite3.Connection, days: int = 14, now: datetime | None = None) -> dict[str, dict]:
    """Per item key over the last `days` days: {"sold_per_day", "price", "days"}.

    sold_per_day counts only hours where sales were estimated, so a partial day or a missed run doesn't
    drag it down. price is the median of the daily average sale prices, or of daily market values
    when nothing sold.
    """
    now = now or datetime.now().astimezone()
    since = local(now - timedelta(days=days)).date().isoformat()
    hours = conn.execute("SELECT COUNT(*) FROM snapshots WHERE compared = 1 AND day >= ?", (since,)).fetchone()[0]
    if not hours:
        return {}
    per_key: dict[str, list[tuple]] = defaultdict(list)
    for key, snaps, s_market, sold, value in conn.execute(
            "SELECT key, snapshots, sum_market, sold_units, sold_value FROM daily WHERE day >= ?", (since,)):
        per_key[key].append((snaps, s_market, sold, value))
    out = {}
    covered_days = hours / 24
    for key, rows in per_key.items():
        sold = sum(r[2] for r in rows)
        sale_prices = [r[3] // r[2] for r in rows if r[2]]
        markets = [r[1] // r[0] for r in rows if r[0]]
        price = statistics.median(sale_prices) if sale_prices else (statistics.median(markets) if markets else None)
        out[key] = {"sold_per_day": sold / covered_days, "price": int(price) if price else None,
                    "days": round(covered_days, 1)}
    return out
