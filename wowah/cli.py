"""Command line: python -m wowah scan"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db, risk, sources, strategies
from .api import BlizzardApi
from .export import export
from .items import blizzard_vendor_prices, load_cache, names
from .market import Flip, build_books, find_cross, find_snipes
from .vendor import find_vendor_flips, vendor_price
from .timezone import stamp

DATA = Path(__file__).resolve().parent.parent / "data"
ROOT_STATE = Path(__file__).resolve().parent.parent / "state"


def fetch_new_snapshot(api, args, conn, now=None, sleep=time.sleep):
    """The current snapshot. If it is already stored and this hour's data isn't out yet (Blizzard publishes at
    about :02), check again every minute for up to --wait-new minutes, so a run started a little early or while
    Blizzard is late still collects the hour. A run started after this hour is stored returns at once."""
    deadline = time.monotonic() + args.wait_new * 60
    while True:
        listings, updated = api.auction_house_snapshot(args.house, args.ruleset)
        if not db.has_snapshot(conn, updated):
            return listings, updated
        current = (now or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
        if updated >= current or time.monotonic() >= deadline:
            return listings, updated
        print(f"Blizzard has not published this hour yet (latest {stamp(updated)}); checking again in a minute")
        sleep(60)
        now = None


def judge(flips: list, books: dict, ours: dict, tk_items: dict, tsm: dict, cut: float) -> list:
    """Cap each flip at what the realm sells, and work out its expected profit (see risk.py)."""
    for f in flips:
        f.sale_rate = (tsm.get(f.key) or {}).get("sale_rate")
        a = risk.assess(f.key, f.sell_price, (ours.get(f.key) or {}).get("sold_per_day"),
                        tk_items.get(f.item_id), f.sale_rate)
        if f.units > a.buy_cap and f.key in books:
            f.units = a.buy_cap
            f.cost = risk.cheapest_cost(books[f.key].levels, f.units)
            f.profit = int(f.sell_price * (1 - cut) * f.units - f.cost)
        f.risk = a
        f.expected = int(a.unit_value(f.sell_price * (1 - cut), f.cost / f.units) * f.units)
    return flips


def gold(copper: int) -> str:
    sign = "-" if copper < 0 else ""
    copper = abs(int(copper))
    g, s, c = copper // 10000, copper // 100 % 100, copper % 100
    if g:
        return f"{sign}{g}g {s:02d}s {c:02d}c"
    if s:
        return f"{sign}{s}s {c:02d}c"
    return f"{sign}{c}c"


def label(flip: Flip, item_names: dict[int, str]) -> str:
    name = item_names.get(flip.item_id, f"item {flip.item_id}")
    variant = flip.key.partition(":")[2]
    return f"{name} [{variant}]" if variant else name


def report(flips: list[Flip], item_names: dict[int, str], house_names: dict[int, str]) -> str:
    head = ["#", "Item", "Type", "Buy at", "Units", "Cost", "List at (each)", "Profit", "ROI", "Listed there",
            "Sold/day", "Usual price", "TSM sale rate"]
    rows = []
    for n, f in enumerate(flips, 1):
        where = house_names[f.buy_house] if f.kind == "snipe" else f"{house_names[f.buy_house]} -> {house_names[f.sell_house]}"
        rows.append([str(n), label(f, item_names), f.kind, where, str(f.units), gold(f.cost),
                     gold(f.sell_price), gold(f.profit), f"{f.roi:.0%}", str(f.dest_supply),
                     "-" if f.sold_per_day is None else f"{f.sold_per_day:.1f}",
                     "-" if f.usual_price is None else gold(f.usual_price),
                     "-" if f.sale_rate is None else f"{f.sale_rate:.0%}"])
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def save_snapshot(house: int, listings: list[dict]) -> Path:
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    path = DATA / "snapshots" / f"{name}-house{house}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        json.dump(listings, fh, separators=(",", ":"))
    return path


def scan(args) -> int:
    api = BlizzardApi(region=args.region)
    t0 = time.time()
    houses = {args.house: "Horde AH"}
    if args.neutral:
        houses[args.neutral] = "Blackwater"
    books = {}
    for house in houses:
        listings, updated = api.auction_house_snapshot(house, args.ruleset)
        if args.save:
            print(f"saved {save_snapshot(house, listings)}")
        books[house] = build_books(listings)
        print(f"house {house} ({houses[house]}): {len(listings)} listings, {len(books[house])} items")

    history, tsm = {}, {}
    if not args.no_history and Path(args.db).exists():
        conn = db.connect(args.db)
        history = sources.blend(db.history(conn, args.history_days),
                                sources.tk_from_db(db.external_latest(conn, "tk")))
        tsm = db.external_latest(conn, "tsm")
    if history:
        days = next(iter(history.values()))["days"]
        print(f"using {days} day(s) of price history")
    else:
        print("no price history yet: results are based on current listings only")
    snipes = find_snipes(books[args.house], args.house, args.cut, args.min_margin, args.min_remaining,
                         history or None, args.min_sold, args.max_days, args.max_roi, args.deep_supply)
    cross = []
    if args.neutral:
        snipes += find_snipes(books[args.neutral], args.neutral, args.neutral_cut, args.min_margin, args.min_remaining)
        cross += find_cross(books[args.neutral], books[args.house], args.neutral, args.house,
                            args.cut, args.min_margin, args.min_cross_supply)
        cross += find_cross(books[args.house], books[args.neutral], args.house, args.neutral,
                            args.neutral_cut, args.min_margin, args.min_cross_supply)

    def top(flips):
        flips = [f for f in flips if f.profit >= args.min_profit * 10000]
        for f in flips:
            f.sale_rate = (tsm.get(f.key) or {}).get("sale_rate")
        return sorted(flips, key=lambda f: f.profit, reverse=True)[: args.top]

    snipes, cross = top(snipes), top(cross)
    item_names = names(api, {f.item_id for f in snipes + cross})
    basis = (f"Only items that sold at least {args.min_sold}/day over the last {next(iter(history.values()))['days']} "
             f"day(s); you buy at most {args.max_days:g} days' worth of sales. Sales are estimates."
             if history else "No price history yet: based on asking prices, not sales. "
             "Check the item sells before buying in bulk.")
    text = (f"# Flips, {stamp()} (Blizzard data from {stamp(updated)})\n\nProfit >= {args.min_profit}g and margin >= {args.min_margin:.0%}, "
            f"after the {args.cut:.0%} AH cut, before deposits. {basis}\n\n"
            f"## Snipes: buy cheap listings, relist in the same AH\n\n{report(snipes, item_names, houses)}\n")
    if args.neutral:
        text += f"\n## Cross-AH: buy in one AH, sell in the other\n\n{report(cross, item_names, houses)}\n"
    print(text)
    if args.out:
        Path(args.out).write_text(text)
        print(f"wrote {args.out}")
    print(f"done in {time.time() - t0:.0f}s")
    return 0


def collect(args) -> int:
    """Add the latest snapshot to the database, store this hour's top flips, optionally export the dashboard."""
    api = BlizzardApi(region=args.region)
    conn = db.connect(args.db)
    listings, updated = fetch_new_snapshot(api, args, conn)
    print(f"house {args.house}: {len(listings)} listings, Blizzard data from {stamp(updated)}")
    changed, books = False, None
    if db.has_snapshot(conn, updated):
        print("no new data since the last run")
    else:
        prev_path = Path(args.state) / "previous.json.gz"
        previous = None
        if prev_path.exists():
            with gzip.open(prev_path, "rt") as fh:
                p = json.load(fh)
            previous = (datetime.fromisoformat(p["updated"]), p["listings"])
        ours = db.history(conn, args.history_days)
        refs = {k: h["price"] for k, h in ours.items() if h["price"]}
        result = db.record(conn, args.house, updated, listings, previous, refs)
        changed = True
        print(f"{result['day']}: {result['sold_units']} units likely sold across {result['items_sold']} items"
              if result["compared"] else f"{result['day']}: first snapshot, no sales estimate yet")

        books = build_books(listings)
        tk = sources.tk_market(args.region, args.house)
        um = sources.umbral_house(args.region, args.house)
        if tk:
            both, sp, sq = sources.compare(books, tk["items"], "ask", "listed", by_id=True)
            src_ts = datetime.fromtimestamp(tk["ts"] / 1000, timezone.utc).isoformat() if tk["ts"] else None
            db.save_check(conn, updated, "tk", src_ts, both, sp, sq)
            print(f"tk.gg ({src_ts}): {both} items in both, {sp} same price, {sq} same quantity")
            db.save_external(conn, updated, "tk", {str(i): {"item_id": i, **t} for i, t in tk["items"].items()})
        if um:
            both, sp, sq = sources.compare(books, um["items"], "minp", "qty")
            src_ts = datetime.fromtimestamp(um["ts"], timezone.utc).isoformat() if um["ts"] else None
            db.save_check(conn, updated, "umbral", src_ts, both, sp, sq)
            print(f"Umbral Market ({src_ts}): {both} items in both, {sp} same price, {sq} same quantity")
            db.save_external(conn, updated, "tsm", {k: v for k, v in um["items"].items()
                                                    if v["sold_per_day"] is not None or v["sale_rate"] is not None})

        if tk or um:
            info, cnames, chk = sources.item_info(tk["items"] if tk else None, um["items"] if um else None,
                                                  db.class_names(conn))
            db.save_item_info(conn, updated, info, cnames)
            print(f"categories: {len(info)} items; {chk['compared']} compared across both sources, "
                  f"{chk['conflicts']} disagreed on subclass (majority kept), {chk['pairs']} class/subclass pairs")

        history = sources.blend(db.history(conn, args.history_days),
                                {i: t for i, t in tk["items"].items()} if tk else
                                sources.tk_from_db(db.external_latest(conn, "tk")))
        tsm = db.external_latest(conn, "tsm")
        flips = find_snipes(books, args.house, args.cut, args.min_margin, args.min_remaining,
                            history or None, args.min_sold, args.max_days, args.max_roi, args.deep_supply)
        tk_items = tk["items"] if tk else {}
        flips = judge(flips, books, db.history(conn, args.history_days), tk_items, tsm, args.cut)
        flips = sorted((f for f in flips if f.profit >= args.min_profit * 10000 and f.expected > 0),
                       key=lambda f: -f.expected)[:args.top]
        tk_vendor = {i: t.get("vendor") for i, t in tk_items.items() if t.get("vendor")}
        # Look up Blizzard's price for every item listed below tk.gg's vendor price, then judge with the best one.
        candidates = {f.item_id for f in find_vendor_flips(books, tk_vendor, min_profit=1, min_margin=0)}
        blizz = blizzard_vendor_prices(api, candidates, Path(args.state) / "vendor_prices.json", time.time())
        for i in sorted(candidates):
            if blizz.get(i) and blizz[i] != tk_vendor.get(i):
                print(f"vendor price for item {i}: Blizzard {blizz[i]}c, tk.gg {tk_vendor.get(i)}c")
        vflips = find_vendor_flips(books, {i: vendor_price(i, tk_vendor.get(i), blizz.get(i))
                                           for i in candidates})[:50]
        db.save_vendor_flips(conn, updated, vflips)
        print(f"vendor flips: {len(vflips)} items listed below vendor price, "
              f"{sum(f.profit for f in vflips) / 10000:.2f}g in total")
        item_names = names(api, {f.item_id for f in flips} | {f.item_id for f in vflips})
        db.save_flips(conn, updated, flips, item_names)
        db.save_items(conn, load_cache())
        print(f"stored {len(flips)} flips")
        watched = db.watch_keys(conn, updated)
        print(f"hourly item history: {db.save_watch(conn, updated, result, watched)} items")
        try:   # extra history for the strategies must never stop the price collection
            staples = strategies.staple_keys(conn, updated)
            print(f"staples history: {strategies.save_staples(conn, updated, result, staples)} items")
        except Exception as err:  # noqa: BLE001
            staples = set()
            print(f"staples history: skipped ({err!r})")
        if tk and tk.get("ts"):
            gaps = db.fill_gaps(conn, datetime.fromtimestamp(tk["ts"] / 1000, timezone.utc), tk["items"],
                                {int(k) for k in watched | staples if ":" not in k})
            if gaps:
                print(f"filled {len(gaps)} missed hour(s) from tk.gg: {', '.join(gaps)}")

        prev_path.parent.mkdir(parents=True, exist_ok=True)
        keep = ("id", "key", "item_id", "unit_price", "quantity", "time_left")
        with gzip.open(prev_path, "wt") as fh:
            json.dump({"updated": updated.isoformat(), "listings": [{k: a[k] for k in keep} for a in listings]},
                      fh, separators=(",", ":"))
    folder = Path(args.auctionator)
    if folder.is_dir():
        new = sum(db.import_auctionator(conn, json.loads(f.read_text())) for f in sorted(folder.glob("*.json")))
        if new:
            print(f"imported {new} Auctionator scan(s)")
            changed = True
    if os.environ.get("GITHUB_OUTPUT"):  # lets the workflow skip uploading when nothing changed
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")
    if args.export:
        # Name the best sellers too, so the dashboard shows names, not IDs.
        top = {i for (i,) in conn.execute(
            "SELECT item_id FROM daily WHERE day >= date('now', '-14 day') GROUP BY key "
            "ORDER BY SUM(sold_value) DESC LIMIT 60")}
        names(api, top)
        db.save_items(conn, load_cache())
        print(f"exported {export(conn, Path(args.export), books=books)} to {args.export}")
    return 0


def export_cmd(args) -> int:
    print(export(db.connect(args.db), Path(args.out)))
    return 0


def vendor_check(args) -> int:
    """Blizzard's Forever vendor price for every item on the AH and every drop of a farmable mob, compared with tk.gg's and with prices checked
    in game. Writes args.out (JSON) and prints a summary."""
    from concurrent.futures import ThreadPoolExecutor
    from .vendor import CONFIRMED

    tk = sources.tk_market(args.region, args.house)
    if not tk:
        print("tk.gg unavailable: no item list")
        return 1
    from .farms import REF
    farm_items = set(json.loads(REF.read_text())["items"]) if REF.exists() else set()   # drops of farmable mobs
    ids = sorted(set(tk["items"]) | set(CONFIRMED) | {int(i) for i in farm_items})
    api = BlizzardApi(region=args.region)
    api.token()

    def fetch(item_id: int):
        try:
            d = api.get(f"/data/wow/item/{item_id}", "static")
            return item_id, {"name": d.get("name"), "sell": d.get("sell_price"), "buy": d.get("purchase_price")}
        except Exception as err:  # noqa: BLE001 - one bad item must not stop the check
            return item_id, {"error": str(err)[:80]}

    found, started = {}, time.time()
    with ThreadPoolExecutor(max_workers=32) as pool:
        for n, (item_id, info) in enumerate(pool.map(fetch, ids), 1):
            found[item_id] = info
            if n % 1000 == 0:
                print(f"{n} of {len(ids)} items checked in {time.time() - started:.0f}s", flush=True)
    rows = {}
    for i in ids:
        t = tk["items"].get(i, {})
        rows[i] = {"name": found[i].get("name") or t.get("name"), "blizzard": found[i].get("sell"),
                   "tk": t.get("vendor"), "in_game": CONFIRMED.get(i), "error": found[i].get("error")}
    Path(args.out).write_text(json.dumps(rows, separators=(",", ":")))
    have = [r for r in rows.values() if r["blizzard"] is not None]
    print(f"items: {len(rows)}; with a Blizzard Forever vendor price: {len(have)}; "
          f"missing from Forever data: {sum(1 for r in rows.values() if r['error'])}")
    print(f"Blizzard equals tk.gg: {sum(1 for r in have if r['blizzard'] == r['tk'])}; "
          f"differs: {sum(1 for r in have if r['tk'] is not None and r['blizzard'] != r['tk'])}")
    for i, price in sorted(CONFIRMED.items()):
        r = rows[i]
        print(f"in game check {i} {r['name']}: in game {price}c, Blizzard {r['blizzard']}c, tk.gg {r['tk']}c, "
              f"{'MATCH' if r['blizzard'] == price else 'MISMATCH'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wowah", description="WoW: Forever auction house flip finder")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="download the AH and list flips")
    s.add_argument("--region", default="eu")
    s.add_argument("--ruleset", type=int, default=1, help="ruleset ID in the URL (1 = PvP; it does not filter)")
    s.add_argument("--house", type=int, default=113, help="your faction AH (113 = EU PvP Horde)")
    s.add_argument("--neutral", type=int, default=0,
                   help="also scan this Blackwater AH for snipes and cross-AH flips (off by default; 116 = EU PvP, unconfirmed)")
    s.add_argument("--cut", type=float, default=0.05, help="faction AH cut on sales")
    s.add_argument("--neutral-cut", type=float, default=0.15, help="Blackwater AH cut on sales")
    s.add_argument("--min-margin", type=float, default=0.10, help="minimum profit per unit, as a share of its cost")
    s.add_argument("--min-profit", type=float, default=1.0, help="minimum total profit per flip, in gold")
    s.add_argument("--min-remaining", type=int, default=3, help="units that must stay listed where you sell")
    s.add_argument("--min-cross-supply", type=int, default=10,
                   help="units the destination AH must already list for a cross-AH flip")
    s.add_argument("--top", type=int, default=25, help="rows per table")
    s.add_argument("--out", help="also write the report to this Markdown file")
    s.add_argument("--save", action="store_true", help="keep the raw snapshot in data/snapshots/")
    s.add_argument("--history-days", type=int, default=14, help="days of price history to use")
    s.add_argument("--min-sold", type=float, default=1.0, help="skip items selling fewer units per day than this")
    s.add_argument("--max-days", type=float, default=3.0, help="buy at most this many days' worth of sales")
    s.add_argument("--no-history", action="store_true", help="ignore price history")
    s.add_argument("--db", default=str(db.DEFAULT_DB), help="price database (from the 'database' release)")
    s.add_argument("--max-roi", type=float, default=3.0,
                   help="drop flips above this return (3 = 300%%) unless the item is deeply listed")
    s.add_argument("--deep-supply", type=int, default=20,
                   help="units that must stay listed for a flip above --max-roi to count")

    c = sub.add_parser("collect", help="add the latest snapshot to the price database (run hourly)")
    c.add_argument("--region", default="eu")
    c.add_argument("--ruleset", type=int, default=1)
    c.add_argument("--house", type=int, default=113)
    c.add_argument("--db", default=str(db.DEFAULT_DB))
    c.add_argument("--state", default=str(ROOT_STATE), help="folder for the previous snapshot")
    c.add_argument("--export", help="also write the dashboard files to this folder")
    c.add_argument("--wait-new", type=float, default=0,
                   help="minutes to keep checking when this hour's data isn't published yet")
    c.add_argument("--auctionator", default=str(DATA / "auctionator"),
                   help="folder of Auctionator scans saved from the dashboard, imported if new")
    for a in s._actions:  # same flip settings as scan
        if a.dest in ("cut", "min_margin", "min_profit", "min_remaining", "min_sold", "max_days", "max_roi",
                      "deep_supply", "history_days"):
            c._add_action(a)
    c.set_defaults(top=50)

    e = sub.add_parser("export", help="write the dashboard files from the database")
    e.add_argument("--db", default=str(db.DEFAULT_DB))
    e.add_argument("--out", default="dashboard")

    v = sub.add_parser("vendor-check", help="compare Blizzard's Forever vendor prices with tk.gg's and in-game ones")
    v.add_argument("--region", default="eu")
    v.add_argument("--house", type=int, default=113)
    v.add_argument("--out", default="vendor_prices.json")

    args = p.parse_args(argv)
    return {"collect": collect, "export": export_cmd, "scan": scan, "vendor-check": vendor_check}[args.cmd](args)
