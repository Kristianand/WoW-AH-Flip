"""Command line: python -m wowah scan"""

from __future__ import annotations

import argparse
import gzip
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from . import history as hist
from .api import BlizzardApi
from .items import names
from .market import Flip, build_books, find_cross, find_snipes

DATA = Path(__file__).resolve().parent.parent / "data"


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
            "Sold/day", "Usual price"]
    rows = []
    for n, f in enumerate(flips, 1):
        where = house_names[f.buy_house] if f.kind == "snipe" else f"{house_names[f.buy_house]} -> {house_names[f.sell_house]}"
        rows.append([str(n), label(f, item_names), f.kind, where, str(f.units), gold(f.cost),
                     gold(f.sell_price), gold(f.profit), f"{f.roi:.0%}", str(f.dest_supply),
                     "-" if f.sold_per_day is None else f"{f.sold_per_day:.1f}",
                     "-" if f.usual_price is None else gold(f.usual_price)])
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def save_snapshot(house: int, listings: list[dict]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    path = DATA / "snapshots" / f"{stamp}-house{house}.json.gz"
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
        listings = api.auction_house(house, args.ruleset)
        if args.save:
            print(f"saved {save_snapshot(house, listings)}")
        books[house] = build_books(listings)
        print(f"house {house} ({houses[house]}): {len(listings)} listings, {len(books[house])} items")

    history = {} if args.no_history else hist.load(args.history_days)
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
        return sorted(flips, key=lambda f: f.profit, reverse=True)[: args.top]

    snipes, cross = top(snipes), top(cross)
    item_names = names(api, {f.item_id for f in snipes + cross})
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    basis = (f"Only items that sold at least {args.min_sold}/day over the last {next(iter(history.values()))['days']} "
             f"day(s); you buy at most {args.max_days:g} days' worth of sales. Sales are estimates."
             if history else "No price history yet: based on asking prices, not sales. "
             "Check the item sells before buying in bulk.")
    text = (f"# Flips, {stamp}\n\nProfit >= {args.min_profit}g and margin >= {args.min_margin:.0%}, "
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
    api = BlizzardApi(region=args.region)
    listings, updated = api.auction_house_snapshot(args.house, args.ruleset)
    print(f"house {args.house}: {len(listings)} listings, updated {updated:%Y-%m-%d %H:%M} UTC")
    print(hist.collect(listings, updated))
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
    s.add_argument("--max-roi", type=float, default=3.0,
                   help="drop flips above this return (3 = 300%%) unless the item is deeply listed")
    s.add_argument("--deep-supply", type=int, default=20,
                   help="units that must stay listed for a flip above --max-roi to count")

    c = sub.add_parser("collect", help="add the latest snapshot to the price history (run hourly)")
    c.add_argument("--region", default="eu")
    c.add_argument("--ruleset", type=int, default=1)
    c.add_argument("--house", type=int, default=113)

    args = p.parse_args(argv)
    return collect(args) if args.cmd == "collect" else scan(args)
