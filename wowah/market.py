"""Price summaries and flip detection. All prices are in copper."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass


@dataclass
class Book:
    """All listings of one item key in one auction house, as price levels (cheapest first)."""
    key: str
    item_id: int
    levels: list[tuple[int, int]]  # (unit_price, quantity)

    @property
    def quantity(self) -> int:
        return sum(q for _, q in self.levels)

    @property
    def floor(self) -> int:
        return self.levels[0][0]


def build_books(listings: list[dict]) -> dict[str, Book]:
    grouped: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    ids: dict[str, int] = {}
    for a in listings:
        grouped[a["key"]][a["unit_price"]] += a["quantity"]
        ids[a["key"]] = a["item_id"]
    return {k: Book(k, ids[k], sorted(v.items())) for k, v in grouped.items()}


def market_value(levels: list[tuple[int, int]], share: float = 0.5) -> int:
    """Quantity-weighted median of the cheapest `share` of units: a floor price one cheap listing can't drag down."""
    total = sum(q for _, q in levels)
    take = max(1, int(total * share))
    target = (take + 1) // 2
    seen = 0
    for price, qty in levels:
        seen += qty
        if seen >= target:
            return price
    return levels[-1][0]


@dataclass
class Flip:
    kind: str            # "snipe" (buy and relist in the same AH) or "cross" (buy in one AH, sell in another)
    key: str
    item_id: int
    buy_house: int
    sell_house: int
    units: int
    cost: int            # total copper spent
    sell_price: int      # unit price to list at
    profit: int          # after the destination AH cut; deposits not included
    dest_supply: int     # units already listed where you sell
    sold_per_day: float | None = None   # from price history, when there is any
    usual_price: int | None = None      # median recent sale price, from price history
    sale_rate: float | None = None      # TSM's region sale rate (share of auctions that sell), if known
    expected: int | None = None         # expected profit after sell chance and lost deposits (see risk.py)
    risk: object | None = None          # risk.Assessment

    @property
    def roi(self) -> float:
        return self.profit / self.cost if self.cost else 0.0


def best_buy(levels: list[tuple[int, int]], resale_for_level, cut: float, min_margin: float,
             max_units: int | None = None):
    """Buy the cheapest levels while each stays profitable; choose the stopping point with the most profit.

    resale_for_level(i) gives the resale unit price if levels[0..i] are bought.
    Returns (units, cost, resale, profit) or None.
    """
    best = None
    units = cost = 0
    for i, (price, qty) in enumerate(levels):
        resale = resale_for_level(i)
        net = resale * (1 - cut)
        if net < price * (1 + min_margin):
            break
        if max_units is not None:
            qty = min(qty, max_units - units)
            if qty <= 0:
                break
        units += qty
        cost += price * qty
        profit = int(net * units - cost)
        if best is None or profit > best[3]:
            best = (units, cost, resale, profit)
    return best


def find_snipes(books: dict[str, Book], house: int, cut: float, min_margin: float,
                min_remaining: int, history: dict[str, dict] | None = None,
                min_sold_per_day: float = 1.0, max_days_of_sales: float = 3.0,
                max_roi: float = 3.0, deep_supply: int = 20) -> list[Flip]:
    """Listings far below the item's usual price in the same AH: buy them, relist just under the next floor.

    A huge return on a thinly listed item usually means the relist price comes from a few silly asking
    prices (e.g. 5 listings at 1,200g), so flips above max_roi are dropped unless at least deep_supply
    units stay listed.

    With price history, the resale price is capped at the usual sale price instead of today's market value, items that sell less than
    min_sold_per_day are skipped, and you buy at most max_days_of_sales days' worth of sales.
    """
    flips = []
    for book in books.values():
        levels = book.levels
        if len(levels) < 2:
            continue
        market = market_value(levels)
        hist = None
        max_units = None
        if history:
            hist = history.get(book.key)
            if not hist or hist["sold_per_day"] < min_sold_per_day or not hist["price"]:
                continue
            market = hist["price"]  # the usual sale price beats today's listings, which the cheap ones can dominate
            max_units = max(1, int(hist["sold_per_day"] * max_days_of_sales))

        def resale(i, levels=levels, market=market):
            # After buying levels 0..i, the new floor is level i+1; never price above market value.
            nxt = levels[i + 1][0] if i + 1 < len(levels) else market
            return min(market, nxt) - 1

        found = best_buy(levels[:-1], resale, cut, min_margin, max_units=max_units)
        if not found:
            continue
        units, cost, price, profit = found
        remaining = book.quantity - units
        if remaining < min_remaining:
            continue
        if profit > max_roi * cost and remaining < deep_supply:
            continue
        flips.append(Flip("snipe", book.key, book.item_id, house, house, units, cost, price, profit, remaining,
                          hist["sold_per_day"] if hist else None, hist["price"] if hist else None))
    return flips


def find_cross(buy: dict[str, Book], sell: dict[str, Book], buy_house: int, sell_house: int,
               sell_cut: float, min_margin: float, min_dest_supply: int,
               max_share: float = 0.5) -> list[Flip]:
    """Items cheaper in one AH than the price you can list them at in another.

    Uses asking prices only: a thin AH can list items at prices nobody pays. Buys are capped at
    max_share of what the destination already lists.
    """
    flips = []
    for key, src in buy.items():
        dest = sell.get(key)
        if not dest or dest.quantity < min_dest_supply:
            continue
        price = min(market_value(dest.levels), dest.floor) - 1
        # Don't flood the destination: buy at most max_share of what it already lists.
        cap = max(1, int(dest.quantity * max_share))
        found = best_buy(src.levels, lambda i, p=price: p, sell_cut, min_margin, max_units=cap)
        if not found:
            continue
        units, cost, price, profit = found
        flips.append(Flip("cross", key, src.item_id, buy_house, sell_house, units, cost, price, profit, dest.quantity))
    return flips
