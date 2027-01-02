"""Dashboard data: small JSON row files made from the database."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from . import db, farms, strategies
from .timezone import local


def _strategies(conn, now, names, cat) -> list[dict]:
    try:   # never let the strategies stop the dashboard files
        return strategies.export_rows(conn, now, names, cat)
    except Exception as err:  # noqa: BLE001
        print(f"strategies: skipped ({err!r})")
        return []


def _farms(conn) -> list[dict]:
    try:   # never let the farms stop the dashboard files
        return farms.farm_rows(conn)
    except Exception as err:  # noqa: BLE001
        print(f"farms: skipped ({err!r})")
        return []


def _guides(conn, books) -> list[dict]:
    try:
        from .guides import guide_rows
        # One text field per profession: the dashboard reads rows of plain values.
        return [{"prof": r["prof"], "data": json.dumps(r, separators=(",", ":"))} for r in guide_rows(conn, books)]
    except Exception as err:  # noqa: BLE001 - the guides must never stop the export
        print(f"profession guides: skipped ({err!r})")
        return []


def _local(ts: str) -> str:
    return local(datetime.fromisoformat(ts)).strftime("%Y-%m-%d %H:%M")


def export(conn: sqlite3.Connection, folder: Path, top_items: int = 100, days: int = 14,
           hours_days: int = 7, books: dict | None = None) -> dict[str, int]:
    folder.mkdir(parents=True, exist_ok=True)
    names = dict(conn.execute("SELECT item_id, name FROM items"))
    cat = {i: (c, sc) for i, c, sc in conn.execute("SELECT item_id, class, subclass FROM item_info")}
    latest = conn.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
    if not latest:
        raise SystemExit("the database has no snapshots yet")
    now = datetime.fromisoformat(latest)
    since_ts = (now - timedelta(days=days)).isoformat()
    since_day = local(now - timedelta(days=days)).date().isoformat()

    snapshots, prev = [], None
    for ts, n, u, c, s, v in conn.execute(
            "SELECT ts, listings, units, compared, sold_units, sold_value FROM snapshots ORDER BY ts"):
        t = datetime.fromisoformat(ts)
        # A snapshot compared with one up to 3 hours earlier holds that many hours of sales.
        hours = max(1.0, min((t - prev).total_seconds() / 3600, 3.0)) if c and prev else 1.0
        prev = t
        if ts >= since_ts:
            snapshots.append({"time": _local(ts), "listings": n, "units": u, "sold_units": s,
                              "sold_gold": round(v / 10000, 2), "compared": bool(c), "hours": round(hours, 2),
                              "source": "blizzard"})
    gaps = [{"time": _local(ts), "listings": None, "units": None, "sold_units": s, "sold_gold": round(v / 10000, 2),
             "compared": True, "hours": 1.0, "source": "tk.gg"}
            for ts, s, v in conn.execute("SELECT ts, sold_units, sold_value FROM gap_hours WHERE ts >= ?", (since_ts,))]
    snapshots = sorted(snapshots + gaps, key=lambda r: r["time"])

    flips = [{"rank": r, "key": key, "item": name or names.get(i) or f"item {i}", "item_id": i,
              "variant": key.partition(":")[2], "units": u, "cost_gold": round(c / 10000, 2),
              "list_at_gold": round(p / 10000, 4), "profit_gold": round(pr / 10000, 2), "roi": roi,
              "listed": li, "sold_per_day": None if spd is None else round(spd, 1),
              "usual_price_gold": None if up is None else round(up / 10000, 4),
              "tsm_sale_rate": None if sr is None else round(sr, 3),
              "class": cat.get(i, (None, None))[0], "subclass": cat.get(i, (None, None))[1],
              "expected_gold": _g(ex, 2), "confidence": conf, "reasons": why, "sale_chance": ch,
              "vendor_gold": _g(ven), "deposit_loss_gold": _g(dl), "realm_sold_per_day": rspd,
              "trend_24h": t24, "trend_7d": t7, "warning": warn}
             for (r, key, i, name, u, c, p, pr, roi, li, spd, up, sr,
                  ex, conf, why, ch, ven, dl, rspd, t24, t7, warn) in conn.execute(
                 "SELECT rank, key, item_id, name, units, cost, sell_price, profit, roi, listed, sold_per_day, "
                 "usual_price, sale_rate, expected, confidence, reasons, sale_chance, vendor, deposit_loss, "
                 "realm_sold_per_day, trend_24h, trend_7d, warning "
                 "FROM flips WHERE ts = (SELECT MAX(ts) FROM flips) ORDER BY rank")]

    hours = db.covered_hours(conn, since_day)
    per_day = 24 / hours if hours else 0
    top = conn.execute(
        "SELECT key, item_id, SUM(sold_units), SUM(sold_value) FROM daily WHERE day >= ? "
        "GROUP BY key HAVING SUM(sold_units) > 0 ORDER BY SUM(sold_value) DESC LIMIT ?",
        (since_day, top_items)).fetchall()
    sellers = [{"key": key, "item": names.get(i) or f"item {i}", "item_id": i, "variant": key.partition(":")[2],
                "sold_per_day": round(s * per_day, 1), "gold_per_day": round(v * per_day / 10000, 2),
                "avg_sale_gold": round(v / s / 10000, 4),
                "class": cat.get(i, (None, None))[0], "subclass": cat.get(i, (None, None))[1]} for key, i, s, v in top]

    keys = list(dict.fromkeys([t[0] for t in top] + [_flip_key(f) for f in flips]))
    daily = []
    if keys:
        marks = ",".join("?" * len(keys))
        for day, key, i, snaps, s_min, s_list, s, v in conn.execute(
                f"SELECT day, key, item_id, snapshots, sum_min, sum_listed, sold_units, sold_value FROM daily "
                f"WHERE day >= ? AND key IN ({marks}) ORDER BY key, day", (since_day, *keys)):
            daily.append({"day": day, "key": key, "item": names.get(i) or f"item {i}", "variant": key.partition(":")[2],
                          "avg_floor_gold": round(s_min / snaps / 10000, 4) if snaps else None,
                          "sold_units": s, "avg_sale_gold": round(v / s / 10000, 4) if s else None})

    checks = [{"time": _local(ts), "source": {"tk": "auctionhouse.tk.gg", "umbral": "Umbral Market"}.get(src, src),
               "items_compared": n, "same_price_pct": round(100 * sp / n, 1) if n else None,
               "same_qty_pct": round(100 * sq / n, 1) if n else None}
              for ts, src, n, sp, sq in conn.execute(
                  "SELECT ts, source, compared, same_price, same_qty FROM checks WHERE ts >= ? ORDER BY ts, source",
                  (since_ts,))]

    vendor = [{"key": key, "item": names.get(i) or f"item {i}", "item_id": i, "variant": key.partition(":")[2],
               "units": u, "cost_gold": _g(c, 4), "vendor_gold": _g(v), "max_price_gold": _g(mp),
               "profit_gold": _g(v * u - c, 4), "check": None, "class": cat.get(i, (None, None))[0],
               "subclass": cat.get(i, (None, None))[1]}
              for key, i, u, c, v, mp in conn.execute(
                  "SELECT key, item_id, units, cost, vendor, max_price FROM vendor_flips "
                  "WHERE ts = ? ORDER BY vendor * units - cost DESC", (latest,))]

    items, item_history = _item_pages(conn, names, flips, keys, now, per_day, since_day, hours_days)

    out = {"snapshots": snapshots, "flips": flips, "top_sellers": sellers, "item_daily": daily, "checks": checks,
           "items": items, "item_history": item_history, "vendor_flips": vendor,
           "strategies": _strategies(conn, now, names, cat), "farms": _farms(conn),
           "all_items": _all_items(conn, names, now, per_day, since_day), "guides": _guides(conn, books)}
    for name, rows in out.items():
        (folder / f"{name}.json").write_text(json.dumps(rows, separators=(",", ":")))
    (folder / "meta.json").write_text(json.dumps({"updated_local": _local(latest), "updated_utc": latest}))
    return {k: len(v) for k, v in out.items()}


def _all_items(conn: sqlite3.Connection, names: dict, now: datetime, per_day: float, since_day: str,
               hours_back: int = 48) -> list[dict]:
    """One compact row for every item ever seen on the AH, so the dashboard can search them all.

    days:  "MMDD,average lowest price,average listed,sold,average sale" joined by "|" (prices in copper)
    hours: "MMDDHH,lowest price,listed,sold" joined by "|"; only hours with a sale
    An item with random-stat versions is one row: its cheapest version, with quantities added up.
    """
    def copper(x):
        return "" if x is None else str(round(x))
    days: dict[int, list] = {}
    sold: dict[int, list] = {}
    for day, i, mn, li, s, v in conn.execute(
            "SELECT day, item_id, MIN(sum_min * 1.0 / snapshots), SUM(sum_listed * 1.0 / snapshots), "
            "SUM(sold_units), SUM(sold_value) FROM daily WHERE day >= ? AND snapshots > 0 "
            "GROUP BY item_id, day ORDER BY item_id, day", (since_day,)):
        days.setdefault(i, []).append(f"{day[5:7]}{day[8:]},{copper(mn)},{round(li)},{s},{copper(v / s if s else None)}")
        t = sold.setdefault(i, [0, 0])
        t[0] += s
        t[1] += v
    hours: dict[int, list] = {}
    for ts, i, mn, li, s in conn.execute(
            "SELECT ts, item_id, MIN(min_price), SUM(listed), SUM(sold_units) FROM hourly "
            "WHERE ts >= ? GROUP BY item_id, ts ORDER BY item_id, ts", ((now - timedelta(hours=hours_back)).isoformat(),)):
        t = _local(ts)
        hours.setdefault(i, []).append(f"{t[5:7]}{t[8:10]}{t[11:13]},{copper(mn)},{li},{s}")
    info = {r[0]: r[1:] for r in conn.execute(
        "SELECT item_id, class, subclass, quality, ilvl, req_level FROM item_info")}
    variants = {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM daily WHERE instr(key, ':') > 0")}
    rows = []
    for i, d in days.items():
        c, sc, q, ilvl, req = info.get(i, (None,) * 5)
        s, v = sold[i]
        rows.append({"item_id": i, "item": names.get(i) or f"item {i}", "class": c, "subclass": sc, "quality": q,
                     "ilvl": ilvl, "req_level": req, "variants": int(i in variants),
                     "sold_per_day": round(s * per_day, 1), "avg_sale": round(v / s) if s else None,
                     "days": "|".join(d), "hours": "|".join(hours.get(i, []))})
    return rows


def _flip_key(f: dict) -> str:
    return f["key"]


def _g(copper, digits: int = 4):
    return None if copper is None else round(copper / 10000, digits)


def _item_pages(conn: sqlite3.Connection, names: dict, flips: list, keys: list, now: datetime, per_day: float,
                since_day: str, hours_days: int) -> tuple[list, list]:
    """Details and hourly history for every item key on the dashboard (flips and best sellers)."""
    if not keys:
        return [], []
    marks = ",".join("?" * len(keys))
    since_h = (now - timedelta(days=hours_days)).isoformat()
    hist = [{"key": k, "time": _local(ts), "floor_gold": _g(mn), "listed": li, "sold": s,
             "avg_sale_gold": _g(v / s) if s else None, "source": "blizzard"}
            for ts, k, mn, li, s, v in conn.execute(
                # watch has every hour of the watched items; hourly (only items that sold) fills earlier hours
                f"SELECT ts, key, min_price, listed, sold_units, sold_value FROM watch "
                f"WHERE ts >= ? AND key IN ({marks}) "
                f"UNION ALL SELECT h.ts, h.key, h.min_price, h.listed, h.sold_units, h.sold_value FROM hourly h "
                f"WHERE h.ts >= ? AND h.key IN ({marks}) "
                f"AND NOT EXISTS (SELECT 1 FROM watch w WHERE w.ts = h.ts AND w.key = h.key) ORDER BY 2, 1",
                (since_h, *keys, since_h, *keys))]
    plain = {int(k): k for k in keys if ":" not in k}
    if plain:
        have = {(h["key"], h["time"]) for h in hist}
        pm = ",".join("?" * len(plain))
        for ts, i, mn, s in conn.execute(
                f"SELECT ts, item_id, min_price, sold_units FROM gap_items WHERE ts >= ? AND item_id IN ({pm})",
                (since_h, *plain)):
            k, t = plain[i], _local(ts)
            if (k, t) not in have:
                hist.append({"key": k, "time": t, "floor_gold": _g(mn), "listed": None, "sold": s,
                             "avg_sale_gold": None, "source": "tk.gg"})
        hist.sort(key=lambda h: (h["key"], h["time"]))
    last = {}
    for h in hist:
        if h.get("source") == "tk.gg":
            continue
        last[h["key"]] = h
    sold = {k: (s, v) for k, s, v in conn.execute(
        f"SELECT key, SUM(sold_units), SUM(sold_value) FROM daily WHERE day >= ? AND key IN ({marks}) GROUP BY key",
        (since_day, *keys))}
    info = {r[0]: r[1:] for r in conn.execute(
        "SELECT item_id, class, subclass, quality, ilvl, req_level FROM item_info")}
    qual = dict(conn.execute("SELECT item_id, quality FROM items WHERE quality IS NOT NULL"))
    tk = _external(conn, "tk")
    tsm = _external(conn, "tsm")
    scans = conn.execute("SELECT scan_ts FROM auctionator_scans ORDER BY scan_ts").fetchall()
    atr: dict[int, list] = {}
    if scans:
        for ts, i, p in conn.execute(
                "SELECT a.scan_ts, a.item_id, a.price FROM auctionator a ORDER BY a.scan_ts"):
            atr.setdefault(i, []).append([_local(ts), _g(p)])
    flip_by_key = {f["key"]: f for f in flips}
    items = []
    for k in keys:
        i = int(k.partition(":")[0])
        c, sc, q, ilvl, req = info.get(i, (None, None, None, None, None))
        s, v = sold.get(k, (0, 0))
        t = tk.get(str(i)) if ":" not in k else None
        m = tsm.get(k) or tsm.get(str(i))
        f = flip_by_key.get(k)
        cur = last.get(k)
        items.append({
            "key": k, "item_id": i, "item": names.get(i) or f"item {i}", "variant": k.partition(":")[2],
            "class": c, "subclass": sc, "quality": q or qual.get(i), "ilvl": ilvl, "req_level": req,
            "floor_gold": cur["floor_gold"] if cur else None, "listed": cur["listed"] if cur else 0,
            "seen": cur["time"] if cur else None,
            "sold_per_day": round(s * per_day, 1) if per_day else None,
            "avg_sale_gold": _g(v / s) if s else None,
            "tk_sold_per_day": _r1(t, "sold_per_day"), "tk_avg_sale_gold": _g(t["avg_sale"]) if t else None,
            "tsm_sold_per_day": _r1(m, "sold_per_day"), "tsm_sale_rate": m["sale_rate"] if m else None,
            "tsm_avg_sale_gold": _g(m["avg_sale"]) if m else None,
            "flip_rank": f["rank"] if f else None, "flip_profit_gold": f["profit_gold"] if f else None,
            "auctionator": atr.get(i, [])[-20:],
        })
    return items, hist


def _r1(row, field):
    return round(row[field], 1) if row and row.get(field) is not None else None


def _external(conn: sqlite3.Connection, source: str) -> dict:
    day = conn.execute("SELECT MAX(day) FROM external WHERE source = ?", (source,)).fetchone()[0]
    return {k: {"sold_per_day": s, "sale_rate": r, "avg_sale": a} for k, s, r, a in conn.execute(
        "SELECT key, sold_per_day, sale_rate, avg_sale FROM external WHERE source = ? AND day = ?", (source, day))}
