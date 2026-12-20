"""SQLite price database.

Every hourly snapshot of the Horde AH adds:
  snapshots  one row per snapshot: listings, units and estimated sales
  hourly     per item that likely sold in that hour: floor price, units listed, units sold, value
  daily      per item and local day: running sums of floor/market/listed and estimated sales
  flips      the top flips found in that snapshot, with names, for the dashboard
  items      item names

Sales are estimates (see sales_between): a listing that shrank was bought; one that vanished with LONG
or VERY_LONG time left, priced at or below the cheapest surviving listing, most likely sold.
external   per day and source, sales figures from auctionhouse.tk.gg ("tk") and TSM via Umbral Market ("tsm")
checks     per snapshot and source, how many items matched our prices exactly
item_info  class, subclass, slot, quality and levels per item (Umbral's IDs, named by tk.gg; item_classes maps them)
auctionator  lowest prices from your own Auctionator scans, saved from the dashboard (data/auctionator/*.json)
Days are in the local time zone (wowah.timezone).
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .market import build_books, market_value
from .timezone import local

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "wowah.db"

SALE_BUCKETS = {"LONG", "VERY_LONG"}
MAX_GAP = timedelta(hours=3)
KEEP_HOURLY = timedelta(days=3)
KEEP_FLIPS = timedelta(days=14)
KEEP_WATCH = timedelta(days=14)
KEEP_EXTERNAL = timedelta(days=30)
KEEP_GAPS = timedelta(days=120)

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
CREATE TABLE IF NOT EXISTS external (
    day TEXT NOT NULL, source TEXT NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL,
    sold_per_day REAL, sale_rate REAL, avg_sale INTEGER,
    PRIMARY KEY (day, source, key)
);
CREATE TABLE IF NOT EXISTS checks (
    ts TEXT NOT NULL, source TEXT NOT NULL, source_ts TEXT, compared INTEGER NOT NULL,
    same_price INTEGER NOT NULL, same_qty INTEGER NOT NULL,
    PRIMARY KEY (ts, source)
);
CREATE TABLE IF NOT EXISTS auctionator_scans (
    scan_ts TEXT PRIMARY KEY,     -- when Auctionator.lua was saved (after a full scan and /reload), UTC ISO
    realm TEXT, scan_day INTEGER, items INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS auctionator (
    scan_ts TEXT NOT NULL, item_id INTEGER NOT NULL, price INTEGER NOT NULL,   -- lowest price in that scan, copper
    PRIMARY KEY (scan_ts, item_id)
);
CREATE TABLE IF NOT EXISTS item_info (
    item_id INTEGER PRIMARY KEY, class_id INTEGER, subclass_id INTEGER, class TEXT, subclass TEXT,
    inv_type INTEGER, quality TEXT, ilvl INTEGER, req_level INTEGER, source TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS item_classes (
    class_id INTEGER NOT NULL, subclass_id INTEGER NOT NULL, class TEXT, subclass TEXT,
    PRIMARY KEY (class_id, subclass_id)
);
CREATE TABLE IF NOT EXISTS watch (
    -- every hour, for each item on the dashboard (recent flips and best sellers): lowest price, quantity listed
    -- and estimated sales, whether or not it sold, so each item has a full hourly history
    ts TEXT NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL,
    min_price INTEGER, listed INTEGER NOT NULL, sold_units INTEGER NOT NULL, sold_value INTEGER NOT NULL,
    PRIMARY KEY (ts, key)
);
CREATE TABLE IF NOT EXISTS vendor_flips (
    ts TEXT NOT NULL, key TEXT NOT NULL, item_id INTEGER NOT NULL,
    units INTEGER NOT NULL, cost INTEGER NOT NULL, vendor INTEGER NOT NULL, max_price INTEGER NOT NULL,
    PRIMARY KEY (ts, key)
);
CREATE TABLE IF NOT EXISTS gap_hours (
    -- an hour no run collected, filled afterwards from auctionhouse.tk.gg's 24-hour series (see fill_gaps)
    ts TEXT PRIMARY KEY, items INTEGER NOT NULL, sold_units INTEGER NOT NULL, sold_value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS gap_items (
    ts TEXT NOT NULL, item_id INTEGER NOT NULL, min_price INTEGER, sold_units INTEGER NOT NULL,
    PRIMARY KEY (ts, item_id)
);
CREATE INDEX IF NOT EXISTS hourly_key ON hourly (key, ts);
CREATE INDEX IF NOT EXISTS daily_key ON daily (key, day);
"""


FLIP_RISK_COLUMNS = [("expected", "INTEGER"), ("confidence", "TEXT"), ("reasons", "TEXT"), ("sale_chance", "REAL"),
                     ("vendor", "INTEGER"), ("deposit_loss", "REAL"), ("realm_sold_per_day", "REAL"),
                     ("trend_24h", "REAL"), ("trend_7d", "REAL"), ("warning", "TEXT")]


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(flips)")}
    if "sale_rate" not in cols:  # added with the TSM source
        conn.execute("ALTER TABLE flips ADD COLUMN sale_rate REAL")
    for col, kind in FLIP_RISK_COLUMNS:  # added with expected profit (risk.py)
        if col not in cols:
            conn.execute(f"ALTER TABLE flips ADD COLUMN {col} {kind}")
    return conn


def sales_between(previous: list[dict], current: list[dict],
                  ref_prices: dict[str, int] | None = None) -> dict[str, list[tuple[int, int]]]:
    """Units that most likely sold between two snapshots, as {key: [(unit_price, units), ...]}.

    A listing that shrank was partly bought: always a sale. A listing that vanished counts as sold only
    if it had LONG or VERY_LONG time left (so it can't have expired), was priced at or below the cheapest
    listing of the same item that survived (buyers take the cheap end; pricier ones that vanish were most
    likely cancelled), and, when a recent sale price is known, at most 3 times that price.
    """
    ref_prices = ref_prices or {}
    now = {a["id"]: a["quantity"] for a in current}
    before = {a["id"] for a in previous}
    floor: dict[str, int] = {}
    for a in current:
        if a["id"] in before:
            k = a["key"]
            floor[k] = min(floor.get(k, a["unit_price"]), a["unit_price"])
    sold: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for a in previous:
        left = now.get(a["id"], 0)
        gone = a["quantity"] - left
        if gone <= 0:
            continue
        if left:  # shrank: partly bought
            sold[a["key"]].append((a["unit_price"], gone))
            continue
        if a.get("time_left") not in SALE_BUCKETS:
            continue
        if a["key"] in floor and a["unit_price"] > floor[a["key"]]:
            continue
        ref = ref_prices.get(a["key"])
        if ref and a["unit_price"] > 3 * ref:
            continue
        sold[a["key"]].append((a["unit_price"], gone))
    return sold


def has_snapshot(conn: sqlite3.Connection, updated: datetime) -> bool:
    return conn.execute("SELECT 1 FROM snapshots WHERE ts = ?", (updated.isoformat(),)).fetchone() is not None


def record(conn: sqlite3.Connection, house: int, updated: datetime, listings: list[dict],
           previous: tuple[datetime, list[dict]] | None, ref_prices: dict[str, int] | None = None) -> dict:
    """Add one snapshot. previous is (time, listings) of the snapshot before, if known."""
    ts = updated.isoformat()
    day = local(updated).date().isoformat()
    sold: dict[str, list[tuple[int, int]]] = {}
    compared = bool(previous and timedelta(0) < updated - previous[0] <= MAX_GAP)
    if compared:
        sold = sales_between(previous[1], listings, ref_prices)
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
    return {"day": day, "compared": compared, "sold_units": sold_units, "items_sold": len(sold), "sold": sold,
            "books": books, "ids": ids}


def prune(conn: sqlite3.Connection, now: datetime, today: str) -> None:
    """Keep the database small: hourly rows for 3 days, flips for 14, daily rows only for items that sold."""
    conn.execute("DELETE FROM hourly WHERE ts < ?", ((now - KEEP_HOURLY).isoformat(),))
    conn.execute("DELETE FROM flips WHERE ts < ?", ((now - KEEP_FLIPS).isoformat(),))
    conn.execute("DELETE FROM watch WHERE ts < ?", ((now - KEEP_WATCH).isoformat(),))
    conn.execute("DELETE FROM vendor_flips WHERE ts < ?", ((now - KEEP_FLIPS).isoformat(),))
    # Filled hours are kept as long as the staples' hourly history (strategies.KEEP_STAPLES), which uses them.
    conn.execute("DELETE FROM gap_hours WHERE ts < ?", ((now - KEEP_GAPS).isoformat(),))
    conn.execute("DELETE FROM gap_items WHERE ts < ?", ((now - KEEP_GAPS).isoformat(),))
    conn.execute("DELETE FROM daily WHERE day < ? AND sold_units = 0", (today,))
    conn.execute("DELETE FROM external WHERE day < ?", (local(now - KEEP_EXTERNAL).date().isoformat(),))
    # TSM's region figures move slowly and only the latest day is used: keep two days of them.
    conn.execute("DELETE FROM external WHERE source = 'tsm' AND day < ?", (local(now - timedelta(days=1)).date().isoformat(),))
    conn.execute("DELETE FROM checks WHERE ts < ?", ((now - KEEP_EXTERNAL).isoformat(),))


def save_flips(conn: sqlite3.Connection, updated: datetime, flips, item_names: dict[int, str]) -> None:
    ts = updated.isoformat()
    with conn:
        conn.execute("DELETE FROM flips WHERE ts = ?", (ts,))
        conn.executemany(
            "INSERT INTO flips (ts, rank, key, item_id, name, units, cost, sell_price, profit, roi, listed, "
            "sold_per_day, usual_price, sale_rate, expected, confidence, reasons, sale_chance, vendor, deposit_loss, "
            "realm_sold_per_day, trend_24h, trend_7d, warning) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
                (ts, n, f.key, f.item_id, item_names.get(f.item_id), f.units, f.cost, f.sell_price, f.profit,
                 round(f.roi, 4), f.dest_supply, f.sold_per_day, f.usual_price, f.sale_rate, f.expected,
                 *_risk_row(f.risk))
                for n, f in enumerate(flips, 1)])


def save_vendor_flips(conn: sqlite3.Connection, updated: datetime, flips) -> None:
    ts = updated.isoformat()
    with conn:
        conn.execute("DELETE FROM vendor_flips WHERE ts = ?", (ts,))
        conn.executemany("INSERT INTO vendor_flips VALUES (?,?,?,?,?,?,?)",
                         [(ts, f.key, f.item_id, f.units, f.cost, f.vendor, f.max_price) for f in flips])


def _risk_row(a) -> tuple:
    if a is None:
        return (None,) * 9
    return (a.confidence, "; ".join(a.reasons) or None, round(a.sale_chance, 3), a.vendor, round(a.deposit_loss, 1),
            None if a.realm_sold_per_day is None else round(a.realm_sold_per_day, 2),
            None if a.trend_24h is None else round(a.trend_24h, 3), None if a.trend_7d is None else round(a.trend_7d, 3),
            a.warning)


def save_external(conn: sqlite3.Connection, updated: datetime, source: str, rows: dict[str, dict]) -> None:
    """Store one source's sales figures for the local day (the latest run of the day wins)."""
    day = local(updated).date().isoformat()
    with conn:
        conn.executemany("INSERT OR REPLACE INTO external VALUES (?,?,?,?,?,?,?)", [
            (day, source, key, r["item_id"], r.get("sold_per_day"), r.get("sale_rate"), r.get("avg_sale"))
            for key, r in rows.items()])


def save_check(conn: sqlite3.Connection, updated: datetime, source: str, source_ts: str | None,
               compared: int, same_price: int, same_qty: int) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?,?,?,?)",
                     (updated.isoformat(), source, source_ts, compared, same_price, same_qty))


def import_auctionator(conn: sqlite3.Connection, scan: dict) -> bool:
    """Store one saved Auctionator scan (as the dashboard saves it). Returns False if it was already stored."""
    ts = datetime.fromtimestamp(scan["fileSaved"] / 1000, timezone.utc).isoformat()
    if conn.execute("SELECT 1 FROM auctionator_scans WHERE scan_ts = ?", (ts,)).fetchone():
        return False
    prices = scan.get("prices") or {}
    with conn:
        conn.execute("INSERT INTO auctionator_scans VALUES (?,?,?,?)",
                     (ts, scan.get("realm"), scan.get("scanDay"), len(prices)))
        conn.executemany("INSERT INTO auctionator VALUES (?,?,?)",
                         [(ts, int(i), int(p)) for i, p in prices.items()])
    return True


def save_item_info(conn: sqlite3.Connection, updated: datetime, info: dict, names: dict) -> None:
    """Store item categories (see sources.item_info) and the class ID to name table."""
    ts = updated.isoformat()
    with conn:
        conn.executemany("INSERT OR REPLACE INTO item_classes VALUES (?,?,?,?)",
                         [(c, s, n[0], n[1]) for (c, s), n in names.items() if c is not None and s is not None])
        conn.executemany("INSERT OR REPLACE INTO item_info VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (i, v["class_id"], v["subclass_id"], v["class"], v["subclass"], v["inv_type"], v["quality"], v["ilvl"],
             v["req_level"], v["source"], ts) for i, v in info.items()])
        conn.executemany("INSERT OR IGNORE INTO items (item_id, name) VALUES (?, ?)",
                         [(i, v["name"]) for i, v in info.items() if v.get("name")])


def class_names(conn: sqlite3.Connection) -> dict:
    return {(c, s): (a, b) for c, s, a, b in conn.execute("SELECT class_id, subclass_id, class, subclass FROM item_classes")}


def external_latest(conn: sqlite3.Connection, source: str) -> dict[str, dict]:
    """The latest stored day of one source: {key: {"sold_per_day", "sale_rate", "avg_sale"}}."""
    day = conn.execute("SELECT MAX(day) FROM external WHERE source = ?", (source,)).fetchone()[0]
    if not day:
        return {}
    return {k: {"sold_per_day": s, "sale_rate": r, "avg_sale": a} for k, s, r, a in conn.execute(
        "SELECT key, sold_per_day, sale_rate, avg_sale FROM external WHERE source = ? AND day = ?", (source, day))}


def save_items(conn: sqlite3.Connection, info: dict[str, dict]) -> None:
    with conn:
        conn.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?)",
                         [(int(k), v.get("name"), v.get("quality")) for k, v in info.items()])


def covered_hours(conn: sqlite3.Connection, since_day: str) -> float:
    """Hours of sales covered by the compared snapshots since a local day. A snapshot compared with one 3 hours
    before it covers 3 hours of sales, so missed runs don't inflate the per-day figures."""
    rows = conn.execute("SELECT ts, compared, day FROM snapshots ORDER BY ts").fetchall()
    total, prev = 0.0, None
    for ts, compared, day in rows:
        t = datetime.fromisoformat(ts)
        if compared and day >= since_day:
            gap = (t - prev).total_seconds() / 3600 if prev else 1.0
            total += min(max(gap, 0.0), MAX_GAP.total_seconds() / 3600)
        prev = t
    return round(total, 2)


def history(conn: sqlite3.Connection, days: int = 14, now: datetime | None = None) -> dict[str, dict]:
    """Per item key over the last `days` days: {"sold_per_day", "price", "days"}.

    sold_per_day counts only hours where sales were estimated, so a partial day or a missed run doesn't
    drag it down. price is the median of the daily average sale prices, or of daily market values
    when nothing sold.
    """
    now = now or datetime.now().astimezone()
    since = local(now - timedelta(days=days)).date().isoformat()
    hours = covered_hours(conn, since)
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


def watch_keys(conn: sqlite3.Connection, now: datetime, top: int = 100, flip_days: int = 7) -> set[str]:
    """Items on the dashboard: every flip of the last week and the best sellers of the last 14 days."""
    keys = {k for (k,) in conn.execute("SELECT DISTINCT key FROM flips WHERE ts >= ?",
                                         ((now - timedelta(days=flip_days)).isoformat(),))}
    since = local(now - timedelta(days=14)).date().isoformat()
    keys |= {k for (k,) in conn.execute(
        "SELECT key FROM daily WHERE day >= ? GROUP BY key HAVING SUM(sold_units) > 0 "
        "ORDER BY SUM(sold_value) DESC LIMIT ?", (since, top))}
    return keys


def save_watch(conn: sqlite3.Connection, updated: datetime, result: dict, keys: set[str]) -> int:
    """Store this hour's price, quantity and sales for the watched items (see watch_keys)."""
    books, sold, ids = result["books"], result["sold"], result["ids"]
    rows = []
    for key in keys:
        item_id = ids.get(key) or int(key.partition(":")[0])
        s = sold.get(key, [])
        rows.append((updated.isoformat(), key, item_id, books[key].floor if key in books else None,
                     books[key].quantity if key in books else 0, sum(q for _, q in s), sum(p * q for p, q in s)))
    with conn:
        conn.executemany("INSERT OR REPLACE INTO watch VALUES (?,?,?,?,?,?,?)", rows)
    return len(rows)


def _dedupe_gaps(conn: sqlite3.Connection) -> None:
    """Drop filled hours that duplicate an earlier filled hour or a stored snapshot (within 30 minutes)."""
    real = [datetime.fromisoformat(t) for (t,) in conn.execute("SELECT ts FROM snapshots")]
    kept, drop = [], []
    for (ts,) in conn.execute("SELECT ts FROM gap_hours ORDER BY ts").fetchall():
        t = datetime.fromisoformat(ts)
        if any(abs((t - o).total_seconds()) < 1800 for o in kept + real):
            drop.append(ts)
        else:
            kept.append(t)
    if drop:
        with conn:
            conn.executemany("DELETE FROM gap_hours WHERE ts = ?", [(t,) for t in drop])
            conn.executemany("DELETE FROM gap_items WHERE ts = ?", [(t,) for t in drop])


def fill_gaps(conn: sqlite3.Connection, tk_ts: datetime, tk_items: dict[int, dict], watch_ids: set[int]) -> list[str]:
    """Fill hours that no run collected, from tk.gg's last 24 hours, so the history has no holes.

    tk.gg keeps, per item, the lowest price and units sold for each of the last 24 hourly Blizzard updates;
    entry 23 is the update at tk_ts, entry 23 - k the one k hours earlier. An hour counts as missed when no
    stored snapshot is within 30 minutes of it, and only hours after the first stored snapshot count. Each
    missed hour gets its total (gap_hours) and, per item, the lowest price and units sold (gap_items) for items
    that sold or are watched. Sales value is units x lowest price, an estimate. Returns the hours filled.
    """
    first = conn.execute("SELECT MIN(ts) FROM snapshots").fetchone()[0]
    if not first or not tk_items:
        return []
    first = datetime.fromisoformat(first)
    _dedupe_gaps(conn)
    since = ((tk_ts - timedelta(hours=25)).isoformat(),)
    snaps = [datetime.fromisoformat(ts) for (ts,) in conn.execute("SELECT ts FROM snapshots WHERE ts >= ?", since)]
    # tk.gg's hour times move by a few seconds between runs: an hour filled earlier counts if within 30 minutes.
    snaps += [datetime.fromisoformat(ts) for (ts,) in conn.execute("SELECT ts FROM gap_hours WHERE ts >= ?", since)]
    filled = []
    for k in range(1, 24):
        hour = tk_ts - timedelta(hours=k)
        if hour <= first or any(abs((s - hour).total_seconds()) < 1800 for s in snaps):
            continue
        ts = hour.isoformat()
        i = 23 - k
        rows, units, value, items = [], 0, 0, 0
        for item_id, t in tk_items.items():
            floors, solds = t.get("hours_floor"), t.get("hours_sold")
            if not floors or not solds or len(floors) != 24 or len(solds) != 24 or solds[i] is None:
                continue
            sold, price = solds[i], floors[i]
            if sold:
                units += sold
                value += sold * (price or 0)
                items += 1
            if sold or item_id in watch_ids:
                rows.append((ts, item_id, price, sold or 0))
        if not rows:
            continue   # tk.gg has no data for that hour either
        with conn:
            conn.execute("INSERT INTO gap_hours VALUES (?,?,?,?)", (ts, items, units, value))
            conn.executemany("INSERT OR REPLACE INTO gap_items VALUES (?,?,?,?)", rows)
        filled.append(ts)
    return filled
