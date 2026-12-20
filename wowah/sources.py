"""Second sources of WoW: Forever AH data, both free, no key, built from the same Blizzard snapshots.

auctionhouse.tk.gg  stricter sales estimates and 30 days of history per house (credit appreciated)
Umbral Market       every listed item with TSM's region sales figures (credit required: "Data by Umbral
                    Market" linking https://umbralmarket.com/forever wherever its data is shown)

Both ask for at most one request per house per hour. Every call here fails soft: on any error it
returns None, so the Blizzard collection never depends on them.
"""

from __future__ import annotations

import gzip
import json
import urllib.request

UA = "WoW-AH-Flip/1.0 (personal flip finder)"
TK = "https://auctionhouse.tk.gg"
UMBRAL = "https://umbralmarket.com/api/forever/v1"


def _get(url: str, timeout: int = 60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def tk_market(region: str, house: int) -> dict | None:
    """{"ts": snapshot ms, "items": {item_id: {...}}} for one house, or None.

    Items are per item ID (variants are merged): ask, listed, sold_per_day (last 24 h scaled to the hours
    that could be compared), avg_sale (copper per unit).
    """
    try:
        d = _get(f"{TK}/api/m/{region}-2-{house}")
    except Exception as e:  # noqa: BLE001 - a second source must never break the run
        print(f"tk.gg: skipped ({e})")
        return None
    f = {n: i for i, n in enumerate(d["f"])}
    items = {}
    for it in d["items"]:
        o = it["o"]
        vol, value, hours = o[f["vol24"]], o[f["value24"]], o[f["flowHours"]]
        items[it["id"]] = {
            "cls": it.get("cls"), "sub": it.get("sub"), "q": it.get("q"), "lvl": it.get("lvl"), "name": it.get("name"),
            "ask": o[f["ask"]], "listed": o[f["listed"]],
            "sold_per_day": vol * 24 / hours if vol is not None and hours else None,
            "avg_sale": value // vol if vol and value else None,
            "vendor": it.get("sell"), "median": o[f["median"]], "open24": o[f["open24"]], "open7d": o[f["open7d"]],
            # last 24 hours, oldest first, the last entry being the hour of "ts": lowest price and units sold
            "hours_floor": it.get("s"), "hours_sold": it.get("v"),
        }
    return {"ts": d.get("t"), "items": items}


def umbral_house(region: str, house: int) -> dict | None:
    """{"ts": unix s, "items": {key: {...}}} for one house, or None.

    Keys are like ours ("id" or "id:bonus,lists"): minp, qty, and TSM's region figures sold_per_day,
    sale_rate and avg_sale (copper).
    """
    try:
        sets = _get(f"{UMBRAL}/houses?region={region}")["sets"]
        match = [(s["set"], fac) for s in sets for fac, h in s["houses"].items() if h == house]
        if not match:
            print(f"Umbral Market: house {house} not listed")
            return None
        st, faction = match[0]
        d = _get(f"{UMBRAL}/items?region={region}&set={st}&faction={faction}")
    except Exception as e:  # noqa: BLE001
        print(f"Umbral Market: skipped ({e})")
        return None
    f = {n: i for i, n in enumerate(d["fields"])}
    items = {}
    for r in d["rows"]:
        key = str(r[f["id"]]) + (f":{r[f['bkey']]}" if r[f["bkey"]] else "")
        avg = r[f["avg_sale"]]
        items[key] = {"item_id": r[f["id"]], "minp": r[f["minp"]], "qty": r[f["qty"]], "name": r[f["name"]],
                      "cls": r[f["cls"]], "sub": r[f["sub"]], "inv": r[f["inv"]], "q": r[f["q"]],
                      "ilvl": r[f["ilvl"]], "req": r[f["req"]],
                      "sold_per_day": r[f["sold_per_day"]], "sale_rate": r[f["sale_rate"]],
                      "avg_sale": int(avg) if avg else None}
    return {"ts": d.get("scanned") or d.get("ts"), "items": items}


def compare(books: dict, items: dict, price: str, qty: str, by_id: bool = False) -> tuple[int, int, int]:
    """How many items both have, and how many have the same floor price and quantity as ours."""
    if by_id:  # merge our variants per item ID, like tk.gg does
        ours: dict = {}
        for b in books.values():
            p, q = ours.get(b.item_id, (None, 0))
            ours[b.item_id] = (b.floor if p is None else min(p, b.floor), q + b.quantity)
    else:
        ours = {k: (b.floor, b.quantity) for k, b in books.items()}
    both = [k for k in ours if k in items]
    same_p = sum(1 for k in both if items[k][price] == ours[k][0])
    same_q = sum(1 for k in both if items[k][qty] == ours[k][1])
    return len(both), same_p, same_q


def blend(ours: dict[str, dict], tk_items: dict | None, min_days: float = 3.0) -> dict[str, dict]:
    """Our price history, with tk.gg's last 24 hours filling in while ours is short.

    tk.gg merges random-stat variants into one item ID, so it only fills plain item keys. Once our own
    history covers min_days days, ours wins.
    """
    out = dict(ours)
    days = next(iter(ours.values()))["days"] if ours else 0
    if not tk_items or days >= min_days:
        return out
    for item_id, t in tk_items.items():
        if t["sold_per_day"] is None or not t["avg_sale"]:
            continue
        key = str(item_id)
        out[key] = {"sold_per_day": t["sold_per_day"], "price": t["avg_sale"], "days": 1.0, "source": "tk"}
    return out


def tk_from_db(rows: dict[str, dict]) -> dict:
    """Stored tk.gg rows (db.external_latest) in the shape blend() takes."""
    return {int(k): {"sold_per_day": r["sold_per_day"], "avg_sale": r["avg_sale"]} for k, r in rows.items()}


QUALITY = {0: "POOR", 1: "COMMON", 2: "UNCOMMON", 3: "RARE", 4: "EPIC", 5: "LEGENDARY", 6: "ARTIFACT", 7: "HEIRLOOM"}


def item_info(tk_items: dict | None, um_items: dict | None, known_names: dict | None = None):
    """Line up item categories from both sources.

    Umbral gives Blizzard's numeric class and subclass IDs, tk.gg their names. Items both list build an
    ID-to-name table (majority wins where they disagree), which then names every item Umbral lists, including
    those tk.gg has as "Unknown". Returns (info per item ID, names per (class_id, subclass_id), check counts).
    """
    tk_items, um_items = tk_items or {}, um_items or {}
    um = {}
    for v in um_items.values():
        um.setdefault(v["item_id"], v)
    votes: dict = {}
    for i, u in um.items():
        t = tk_items.get(i)
        if t and t.get("cls") and t["cls"] != "Unknown" and u.get("cls") is not None:
            pair = (u["cls"], u["sub"])
            votes.setdefault(pair, {}).setdefault((t["cls"], t["sub"]), 0)
            votes[pair][(t["cls"], t["sub"])] += 1
    names = {pair: max(v.items(), key=lambda kv: kv[1])[0] for pair, v in votes.items()}
    for pair, n in (known_names or {}).items():
        names.setdefault(pair, n)
    conflicts = sum(sum(v.values()) - max(v.values()) for v in votes.values())
    compared = sum(sum(v.values()) for v in votes.values())

    info = {}
    for i, u in um.items():
        pair = (u.get("cls"), u.get("sub"))
        cls, sub = names.get(pair, (None, None))
        q = u.get("q")
        info[i] = {"class_id": pair[0], "subclass_id": pair[1], "class": cls, "subclass": sub,
                   "inv_type": u.get("inv"), "quality": QUALITY.get(q, q) if isinstance(q, int) else q,
                   "ilvl": u.get("ilvl"), "req_level": u.get("req"), "name": u.get("name"), "source": "umbral"}
    for i, t in tk_items.items():
        if i in info:
            if not info[i]["name"] and t.get("name"):
                info[i]["name"] = t["name"]
            continue
        known = t.get("cls") and t["cls"] != "Unknown"
        info[i] = {"class_id": None, "subclass_id": None, "class": t["cls"] if known else None,
                   "subclass": t["sub"] if known else None, "inv_type": None, "quality": t.get("q"),
                   "ilvl": t.get("lvl"), "req_level": None, "name": t.get("name"), "source": "tk"}
    return info, names, {"compared": compared, "conflicts": conflicts, "pairs": len(names)}
