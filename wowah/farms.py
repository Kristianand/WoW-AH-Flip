"""Gold per kill for every hostile open-world mob in WoW Forever: drop chances from data/farm_mobs.json
(see tools/build_farm_ref.py) valued at the latest Horde AH prices or, where the AH pays less or the item
cannot be sold there, at its vendor price. Gold per hour is worked out on the dashboard from your own kills
per hour; here everything is per kill, in copper."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from statistics import median

AH_CUT = 0.05
MIN_SOLD = 2.0       # an item must sell at least this many a day on the AH to be valued at AH prices
RARE = 0.02          # drops under 2% a kill count as rare: real on average, but lumpy
ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "data" / "farm_mobs.json"
VENDOR_FILES = (ROOT / "data" / "vendor_prices.json", ROOT / "state" / "vendor_prices.json")


def ah_prices(conn: sqlite3.Connection, days: int = 3) -> tuple[dict[int, float], dict[int, float]]:
    """Usual lowest price (median of the last days' daily averages) and units sold a day, per item.
    Random-stat items take the median over their versions."""
    all_days = [d for (d,) in conn.execute("SELECT DISTINCT day FROM daily ORDER BY day DESC LIMIT ?", (days + 1,))]
    if not all_days:
        return {}, {}
    full = all_days[1:] or all_days          # the newest day is still running
    plain, variants, sold = defaultdict(list), defaultdict(lambda: defaultdict(list)), defaultdict(float)
    q = f"SELECT day, key, item_id, snapshots, sum_min, sold_units FROM daily WHERE day IN ({','.join('?' * len(all_days))})"
    for day, key, i, n, smin, su in conn.execute(q, all_days):
        if n:
            (plain[i] if key == str(i) else variants[i][key]).append(smin / n)
        if day in full:
            sold[i] += su / len(full)
    price = {i: median(v) for i, v in plain.items()}
    for i, ks in variants.items():
        price.setdefault(i, median(median(v) for v in ks.values()))
    return price, dict(sold)


def forever_vendor(*files: Path) -> dict[int, int]:
    """Forever vendor prices: checked in game, else Blizzard's Forever item data (vendor_prices.json from the
    vendor check, and the collect run's own cache)."""
    from .vendor import CONFIRMED
    out: dict[int, int] = {}
    for f in files:
        if not f or not f.exists():
            continue
        for k, v in json.loads(f.read_text()).items():
            price = v.get("blizzard") if "blizzard" in v else v.get("sell")
            if price:
                out[int(k)] = price
    out.update(CONFIRMED)
    return out


def farm_rows(conn: sqlite3.Connection, vendor: dict[int, int] | None = None, ref: Path = REF) -> list[dict]:
    if not ref.exists():
        return []
    vendor = forever_vendor(*VENDOR_FILES) if vendor is None else vendor
    data = json.loads(ref.read_text())
    items = {int(k): v for k, v in data["items"].items()}
    price, sold = ah_prices(conn)

    def value(i: int) -> tuple[float, str, float]:
        it = items.get(i, {})
        v, how = vendor.get(i), "vendor"
        if not v and it.get("classic_vendor"):
            v, how = it["classic_vendor"], "vendor (Classic price, unverified)"
        ah, spd = price.get(i), sold.get(i, 0.0)
        if ah and not it.get("bop") and spd >= MIN_SOLD and ah * (1 - AH_CUT) > (v or 0):
            return ah * (1 - AH_CUT), "AH", spd
        return float(v or 0), how, spd

    rows = []
    for m in data["mobs"]:
        parts = {"vendor": 0.0, "vendor_unverified": 0.0, "ah_steady": 0.0, "ah_rare": 0.0}
        det = []
        for k, cnt in m["drops"].items():
            i = int(k)
            unit, how, spd = value(i)
            if unit <= 0:
                continue
            ev = cnt * unit
            if how == "AH":
                parts["ah_rare" if cnt < RARE else "ah_steady"] += ev
            else:
                parts["vendor" if how == "vendor" else "vendor_unverified"] += ev
            it = items.get(i, {})
            det.append({"item_id": i, "item": it.get("name") or f"item {i}",
                        "per_kill": round(cnt, 3) if cnt >= 0.01 else cnt, "unit": round(unit), "how": how, "ev": round(ev),
                        "sold_per_day": round(spd)})
        skin, skin_det = 0.0, []
        for k, cnt in m["skin"].items():
            unit, how, spd = value(int(k))
            skin += cnt * unit
            skin_det.append({"item_id": int(k), "item": items.get(int(k), {}).get("name") or k, "per_kill": cnt,
                             "unit": round(unit), "how": how, "sold_per_day": round(spd)})
        total = m["coin"] + sum(parts.values())
        if total < 20 and m["max_level"] >= 10:   # under 20 copper a kill past level 10: not a farm
            continue
        det.sort(key=lambda d: -d["ev"])
        rows.append({**{k: m[k] for k in ("npc_id", "name", "min_level", "max_level", "elite", "zone", "spawns",
                                           "respawn_s", "coin")},
                     **{k: round(v) for k, v in parts.items()}, "skin": round(skin),
                     "per_kill": round(total), "drops": [d for d in det[:3] if d["ev"] >= 0.5],
                     "skin_items": skin_det[:1]})
    rows.sort(key=lambda r: -r["per_kill"])
    for r in rows:                      # shorter names for the vendor sources keep the file small
        for d in r["drops"] + r["skin_items"]:
            d["how"] = {"vendor (Classic price, unverified)": "vendor?"}.get(d["how"], d["how"])
    return rows
