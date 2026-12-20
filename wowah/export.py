"""Dashboard data: small JSON row files made from the database."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .timezone import local


def _local(ts: str) -> str:
    return local(datetime.fromisoformat(ts)).strftime("%Y-%m-%d %H:%M")


def export(conn: sqlite3.Connection, folder: Path, top_items: int = 60, days: int = 14) -> dict[str, int]:
    folder.mkdir(parents=True, exist_ok=True)
    names = dict(conn.execute("SELECT item_id, name FROM items"))
    cat = {i: (c, sc) for i, c, sc in conn.execute("SELECT item_id, class, subclass FROM item_info")}
    latest = conn.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
    if not latest:
        raise SystemExit("the database has no snapshots yet")
    now = datetime.fromisoformat(latest)
    since_ts = (now - timedelta(days=days)).isoformat()
    since_day = local(now - timedelta(days=days)).date().isoformat()

    snapshots = [{"time": _local(ts), "listings": n, "units": u, "sold_units": s, "sold_gold": round(v / 10000, 2),
                  "compared": bool(c)}
                 for ts, n, u, c, s, v in conn.execute(
                     "SELECT ts, listings, units, compared, sold_units, sold_value FROM snapshots "
                     "WHERE ts >= ? ORDER BY ts", (since_ts,))]

    flips = [{"rank": r, "item": name or names.get(i) or f"item {i}", "item_id": i,
              "variant": key.partition(":")[2], "units": u, "cost_gold": round(c / 10000, 2),
              "list_at_gold": round(p / 10000, 4), "profit_gold": round(pr / 10000, 2), "roi": roi,
              "listed": li, "sold_per_day": None if spd is None else round(spd, 1),
              "usual_price_gold": None if up is None else round(up / 10000, 4),
              "tsm_sale_rate": None if sr is None else round(sr, 3),
              "class": cat.get(i, (None, None))[0], "subclass": cat.get(i, (None, None))[1]}
             for r, key, i, name, u, c, p, pr, roi, li, spd, up, sr in conn.execute(
                 "SELECT rank, key, item_id, name, units, cost, sell_price, profit, roi, listed, sold_per_day, "
                 "usual_price, sale_rate FROM flips WHERE ts = (SELECT MAX(ts) FROM flips) ORDER BY rank")]

    hours = conn.execute("SELECT COUNT(*) FROM snapshots WHERE compared = 1 AND day >= ?", (since_day,)).fetchone()[0]
    per_day = 24 / hours if hours else 0
    top = conn.execute(
        "SELECT key, item_id, SUM(sold_units), SUM(sold_value) FROM daily WHERE day >= ? "
        "GROUP BY key HAVING SUM(sold_units) > 0 ORDER BY SUM(sold_value) DESC LIMIT ?",
        (since_day, top_items)).fetchall()
    sellers = [{"item": names.get(i) or f"item {i}", "item_id": i, "variant": key.partition(":")[2],
                "sold_per_day": round(s * per_day, 1), "gold_per_day": round(v * per_day / 10000, 2),
                "avg_sale_gold": round(v / s / 10000, 4),
                "class": cat.get(i, (None, None))[0], "subclass": cat.get(i, (None, None))[1]} for key, i, s, v in top]

    keys = [t[0] for t in top]
    daily = []
    if keys:
        marks = ",".join("?" * len(keys))
        for day, key, i, snaps, s_min, s_list, s, v in conn.execute(
                f"SELECT day, key, item_id, snapshots, sum_min, sum_listed, sold_units, sold_value FROM daily "
                f"WHERE day >= ? AND key IN ({marks}) ORDER BY key, day", (since_day, *keys)):
            daily.append({"day": day, "item": names.get(i) or f"item {i}", "variant": key.partition(":")[2],
                          "avg_floor_gold": round(s_min / snaps / 10000, 4) if snaps else None,
                          "sold_units": s, "avg_sale_gold": round(v / s / 10000, 4) if s else None})

    checks = [{"time": _local(ts), "source": {"tk": "auctionhouse.tk.gg", "umbral": "Umbral Market"}.get(src, src),
               "items_compared": n, "same_price_pct": round(100 * sp / n, 1) if n else None,
               "same_qty_pct": round(100 * sq / n, 1) if n else None}
              for ts, src, n, sp, sq in conn.execute(
                  "SELECT ts, source, compared, same_price, same_qty FROM checks WHERE ts >= ? ORDER BY ts, source",
                  (since_ts,))]

    out = {"snapshots": snapshots, "flips": flips, "top_sellers": sellers, "item_daily": daily, "checks": checks}
    for name, rows in out.items():
        (folder / f"{name}.json").write_text(json.dumps(rows, separators=(",", ":")))
    (folder / "meta.json").write_text(json.dumps({"updated_local": _local(latest), "updated_utc": latest}))
    return {k: len(v) for k, v in out.items()}
