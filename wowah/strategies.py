"""Trading strategies that need a longer price history than single flips: when in the day and week staples are
cheapest and dearest, and which staples are running short.

Every hour the ~250 best-selling staples (stackable goods that sell every day) get their lowest price, quantity
listed and units sold stored in staple_hours, kept for 4 months. export() turns that into strategies.json.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from statistics import median

from .timezone import local

STAPLE_CLASSES = ("Trade Goods", "Consumable", "Reagent", "Projectile", "Gem")
KEEP_STAPLES = timedelta(days=120)
AH_CUT = 0.05

SCHEMA = """
CREATE TABLE IF NOT EXISTS staple_hours (
    ts TEXT NOT NULL, item_id INTEGER NOT NULL,
    min_price INTEGER, listed INTEGER NOT NULL, sold_units INTEGER NOT NULL,
    PRIMARY KEY (ts, item_id)
) WITHOUT ROWID;
"""

# Days of data before a pattern counts as early (worth a look) and as ready (worth trading on).
HOUR_DAYS = (2, 7)
WEEK_DAYS = (14, 28)


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def staple_keys(conn: sqlite3.Connection, now: datetime, top: int = 250, min_per_day: float = 10) -> set[str]:
    """The best-selling staples of the last week, by gold traded: no variants, at least min_per_day sold."""
    since = local(now - timedelta(days=7)).date().isoformat()
    marks = ",".join("?" * len(STAPLE_CLASSES))
    rows = conn.execute(
        f"SELECT d.key FROM daily d JOIN item_info i ON i.item_id = d.item_id "
        f"WHERE d.day >= ? AND d.key NOT LIKE '%:%' AND i.class IN ({marks}) "
        f"GROUP BY d.key HAVING SUM(d.sold_units) * 1.0 / COUNT(DISTINCT d.day) >= ? "
        f"ORDER BY SUM(d.sold_value) DESC LIMIT ?", (since, *STAPLE_CLASSES, min_per_day, top))
    return {k for (k,) in rows}


def save_staples(conn: sqlite3.Connection, updated: datetime, result: dict, keys: set[str]) -> int:
    ensure(conn)
    books, sold = result["books"], result["sold"]
    rows = [(updated.isoformat(), int(k), books[k].floor if k in books else None,
             books[k].quantity if k in books else 0, sum(q for _, q in sold.get(k, [])))
            for k in keys]
    with conn:
        conn.executemany("INSERT OR REPLACE INTO staple_hours VALUES (?,?,?,?,?)", rows)
        conn.execute("DELETE FROM staple_hours WHERE ts < ?", ((updated - KEEP_STAPLES).isoformat(),))
    return len(rows)


def _status(days: float, early: int, ready: int) -> str:
    return "ready" if days >= ready else "early" if days >= early else "collecting"


def _prices(conn: sqlite3.Connection, since: str) -> dict[int, list[tuple[datetime, int]]]:
    """Hourly lowest prices per staple: staple_hours, plus the hourly and tk.gg-filled rows from before it."""
    out: dict[int, dict[str, int]] = {}
    for ts, i, p in conn.execute(
            "SELECT ts, item_id, min_price FROM gap_items WHERE ts >= ? AND min_price > 0 "
            "UNION ALL SELECT ts, item_id, min_price FROM hourly WHERE ts >= ? AND key NOT LIKE '%:%' AND min_price > 0 "
            "UNION ALL SELECT ts, item_id, min_price FROM staple_hours WHERE ts >= ? AND min_price > 0",
            (since, since, since)):
        out.setdefault(i, {})[ts[:13]] = p     # one price per hour; later sources win
    return {i: sorted((datetime.fromisoformat(h + ":00:00+00:00"), p) for h, p in hours.items())
            for i, hours in out.items()}


def time_of_day(conn, ids: set[int], names, cat, since: str, sold_per_day: dict[int, float]) -> dict:
    """Per staple, its price in each hour of the day (your time) relative to that day's median."""
    rows, days_seen = [], set()
    for i, series in _prices(conn, since).items():
        if i not in ids:
            continue
        by_day: dict[str, list[tuple[int, int]]] = {}
        for t, p in series:
            lt = local(t)
            by_day.setdefault(lt.date().isoformat(), []).append((lt.hour, p))
        rel: dict[int, list[float]] = {}
        full = 0
        for day, hp in by_day.items():
            if len(hp) < 12:
                continue          # need most of a day to know its median
            full += 1
            days_seen.add(day)
            m = median(p for _, p in hp)
            for h, p in hp:
                if 1 / 3 <= p / m <= 3:   # a sold-out hour or one stray listing says nothing about the hour
                    rel.setdefault(h, []).append(p / m)
        if not full:
            continue
        profile = [round(median(rel[h]), 4) if h in rel else None for h in range(24)]
        known = [(v, h) for h, v in enumerate(profile) if v]
        if len(known) < 12:
            continue
        (lo, lo_h), (hi, hi_h) = min(known), max(known)
        recent = median(p for _, p in series[-24:])
        spread = hi / lo * (1 - AH_CUT) - 1
        per_day = sold_per_day.get(i, 0)
        rows.append({"item_id": i, "item": names.get(i) or f"item {i}", "class": cat.get(i, (None, None))[0],
                     "subclass": cat.get(i, (None, None))[1], "days": full, "sold_per_day": round(per_day, 1),
                     "buy_hour": lo_h, "buy_gold": round(recent * lo / 10000, 4),
                     "sell_hour": hi_h, "sell_gold": round(recent * hi / 10000, 4),
                     "spread_pct": round(100 * spread, 1), "profile": profile,
                     "score": spread * per_day * recent})
    rows = sorted((r for r in rows if r["spread_pct"] >= 3), key=lambda r: -r["score"])[:40]
    for r in rows:
        r.pop("score")
    days = len(days_seen)
    status = _status(days, *HOUR_DAYS)
    # With under 2 full days, a day's trend looks like a time-of-day pattern: show nothing yet.
    return {"id": "time_of_day", "days": days, "status": status, "needs_days": HOUR_DAYS[1],
            "rows": rows if status != "collecting" else []}


def weekday(conn, ids: set[int], names, cat, since_day: str, sold_per_day: dict[int, float]) -> dict:
    """Per staple, its average lowest price on each weekday relative to its average over the period."""
    per: dict[int, dict[str, float]] = {}
    for day, i, s, n in conn.execute(
            "SELECT day, item_id, sum_min, snapshots FROM daily WHERE day >= ? AND key NOT LIKE '%:%' "
            "AND snapshots >= 12", (since_day,)):
        if i in ids and s:
            per.setdefault(i, {})[day] = s / n
    all_days = {d for v in per.values() for d in v}
    rows = []
    for i, days in per.items():
        if len(days) < 7:
            continue
        m = median(days.values())
        wd: dict[int, list[float]] = {}
        for d, p in days.items():
            wd.setdefault(datetime.fromisoformat(d).weekday(), []).append(p / m)
        profile = [round(median(wd[k]), 4) if k in wd else None for k in range(7)]
        known = [(v, k) for k, v in enumerate(profile) if v]
        if len(known) < 7:
            continue
        (lo, lo_d), (hi, hi_d) = min(known), max(known)
        spread = hi / lo * (1 - AH_CUT) - 1
        rows.append({"item_id": i, "item": names.get(i) or f"item {i}", "class": cat.get(i, (None, None))[0],
                     "subclass": cat.get(i, (None, None))[1], "days": len(days),
                     "sold_per_day": round(sold_per_day.get(i, 0), 1), "buy_day": lo_d, "sell_day": hi_d,
                     "buy_gold": round(m * lo / 10000, 4), "sell_gold": round(m * hi / 10000, 4),
                     "spread_pct": round(100 * spread, 1), "profile": profile,
                     "score": spread * sold_per_day.get(i, 0) * m})
    rows = sorted((r for r in rows if r["spread_pct"] >= 3), key=lambda r: -r["score"])[:40]
    for r in rows:
        r.pop("score")
    days = len(all_days)
    status = _status(days, *WEEK_DAYS)
    return {"id": "weekday", "days": days, "status": status, "needs_days": WEEK_DAYS[1],
            "rows": rows if status != "collecting" else []}


def low_supply(conn, names, cat, now: datetime) -> dict:
    """Staples with less than half a day of sales listed: the price tends to rise until someone restocks."""
    ensure(conn)
    latest = conn.execute("SELECT MAX(ts) FROM staple_hours").fetchone()[0]
    since = (now - timedelta(hours=72)).isoformat()
    rows = []
    if latest:
        hours = max(1, conn.execute("SELECT COUNT(DISTINCT ts) FROM staple_hours WHERE ts >= ?", (since,)).fetchone()[0])
        stats = {i: (s, ps) for i, s, ps in conn.execute(
            "SELECT item_id, SUM(sold_units), GROUP_CONCAT(min_price) FROM staple_hours WHERE ts >= ? "
            "GROUP BY item_id", (since,))}
        for i, p, listed in conn.execute("SELECT item_id, min_price, listed FROM staple_hours WHERE ts = ?", (latest,)):
            sold, prices = stats.get(i, (0, ""))
            per_day = sold * 24 / hours
            ps = [int(x) for x in (prices or "").split(",") if x]
            if per_day < 10 or not ps:
                continue
            usual = median(ps)
            supply = listed / per_day
            if supply >= 0.5:
                continue
            rows.append({"item_id": i, "item": names.get(i) or f"item {i}", "class": cat.get(i, (None, None))[0],
                         "subclass": cat.get(i, (None, None))[1], "listed": listed, "sold_per_day": round(per_day, 1),
                         "days_of_supply": round(supply, 2), "floor_gold": round(p / 10000, 4) if p else None,
                         "usual_gold": round(usual / 10000, 4),
                         "vs_usual_pct": round(100 * (p / usual - 1), 1) if p else None})
    rows.sort(key=lambda r: r["days_of_supply"])
    hours_kept = conn.execute("SELECT COUNT(DISTINCT ts) FROM staple_hours").fetchone()[0]
    return {"id": "low_supply", "days": round(hours_kept / 24, 1),
            "status": "ready" if hours_kept >= 24 else "early" if hours_kept else "collecting",
            "needs_days": 1, "rows": rows[:40]}


BUY_HOURS = range(6, 13)      # 06:00-12:00 your time: few buyers, prices at their lowest
SELL_HOURS = range(18, 22)    # 18:00-21:00: raid time, most buyers


def day_trade(conn, names, cat, now: datetime, days: int = 7, min_gain: float = 0.10,
              margin: float = 0.08, share: float = 0.10) -> dict:
    """Staples that were cheaper in the morning than in the evening by at least 10% after the AH cut on every
    recent day: buy in the morning,
    list in the evening. Pay at most keeps an 8% margin under the lowest evening price seen; Buy up to is a tenth
    of a day's sales, so your listings don't swamp the evening."""
    ensure(conn)
    ids = {i for (i,) in conn.execute("SELECT DISTINCT item_id FROM staple_hours")}
    since = (now - timedelta(days=days)).isoformat()
    series = _prices(conn, since)
    hours = max(1, conn.execute("SELECT COUNT(DISTINCT ts) FROM staple_hours WHERE ts >= ?",
                                ((now - timedelta(hours=48)).isoformat(),)).fetchone()[0])
    sold = dict(conn.execute("SELECT item_id, SUM(sold_units) FROM staple_hours WHERE ts >= ? GROUP BY item_id",
                             ((now - timedelta(hours=48)).isoformat(),)))
    eve: dict[int, list[int]] = {}
    for i, ts, u in conn.execute("SELECT item_id, ts, sold_units FROM staple_hours WHERE ts >= ?", (since,)):
        if local(datetime.fromisoformat(ts)).hour in SELL_HOURS:
            eve.setdefault(i, []).append(u)
    latest = conn.execute("SELECT MAX(ts) FROM staple_hours").fetchone()[0]
    now_price = dict(conn.execute("SELECT item_id, min_price FROM staple_hours WHERE ts = ?", (latest,))) if latest else {}
    rows, all_days = [], set()
    for i in ids:
        by_day: dict[str, dict[int, int]] = {}
        for t, p in series.get(i, []):
            lt = local(t)
            by_day.setdefault(lt.date().isoformat(), {})[lt.hour] = p
        pairs = []
        for day, hp in sorted(by_day.items()):
            am = [hp[h] for h in BUY_HOURS if h in hp]
            pm = [hp[h] for h in SELL_HOURS if h in hp]
            if len(am) >= 4 and len(pm) >= 3:
                pairs.append((day, median(am), median(pm)))
        if len(pairs) < 2:
            continue
        all_days.update(d for d, _, _ in pairs)
        gains = [pm * (1 - AH_CUT) / am - 1 for _, am, pm in pairs]
        if min(gains) < min_gain:
            continue
        list_at = min(pm for _, _, pm in pairs)
        pay_max = min(median(am for _, am, _ in pairs), list_at * (1 - AH_CUT) / (1 + margin))
        per_day = (sold.get(i) or 0) * 24 / hours
        units = max(1, int(per_day * share))
        cur = now_price.get(i)
        rows.append({"item_id": i, "item": names.get(i) or f"item {i}", "class": cat.get(i, (None, None))[0],
                     "subclass": cat.get(i, (None, None))[1], "pay_max_gold": round(pay_max / 10000, 4),
                     "list_at_gold": round(list_at / 10000, 4), "units": units,
                     "cost_gold": round(pay_max * units / 10000, 2),
                     "profit_gold": round((list_at * (1 - AH_CUT) - pay_max) * units / 10000, 2),
                     "lowest_now_gold": round(cur / 10000, 4) if cur else None,
                     "days_held": len(pairs), "min_gain_pct": round(100 * min(gains), 1),
                     "sold_per_day": round(per_day, 1),
                     "evening_sold_per_hour": round(median(eve[i]), 1) if eve.get(i) else None})
    rows.sort(key=lambda r: -r["profit_gold"])
    n = len(all_days)
    return {"id": "day_trade", "days": n, "status": _status(n, 2, 7), "needs_days": 7,
            "data_time": local(datetime.fromisoformat(latest)).strftime("%Y-%m-%d %H:%M") if latest else None,
            "rows": rows[:30]}


def export_rows(conn: sqlite3.Connection, now: datetime, names: dict, cat: dict) -> list[dict]:
    ensure(conn)
    ids = {int(k) for k in staple_keys(conn, now)} | {i for (i,) in conn.execute("SELECT DISTINCT item_id FROM staple_hours")}
    since = (now - timedelta(days=28)).isoformat()
    since_day = local(now - timedelta(days=56)).date().isoformat()
    week = local(now - timedelta(days=7)).date().isoformat()
    sold_per_day = {i: s / max(1, n) for i, s, n in conn.execute(
        "SELECT item_id, SUM(sold_units), COUNT(DISTINCT day) FROM daily WHERE day >= ? AND key NOT LIKE '%:%' "
        "GROUP BY item_id", (week,))}
    return [time_of_day(conn, ids, names, cat, since, sold_per_day),
            weekday(conn, ids, names, cat, since_day, sold_per_day),
            low_supply(conn, names, cat, now),
            day_trade(conn, names, cat, now)]
