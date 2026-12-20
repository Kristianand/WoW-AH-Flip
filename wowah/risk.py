"""How likely a flip is to pay off: a sales cap, a confidence label, a price trend and an expected profit.

A flip's plain profit assumes every unit sells at the relist price. Here each flip is judged on:

- realm sales per day: the lower of our own estimate and auctionhouse.tk.gg's last 24 hours (both are for
  this auction house), so one source's bad hour can't make a slow item look busy;
- a buy cap of DAYS_OF_SALES days of those sales, so you don't buy more than the market takes;
- the chance a unit sells within SELL_TRIES listings, from TSM's region sale rate (share of auctions that
  sell); a unit that doesn't sell is counted as resold at what it cost (no gain, no loss);
- deposits lost on listings that don't sell (WoW returns the deposit when an auction sells);
- the price trend from tk.gg: the last 24 hours' median against the price 24 hours and 7 days ago.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

DAYS_OF_SALES = 2.0      # buy at most this many days of realm sales
SELL_TRIES = 3           # listings per unit before giving up and vendoring it
DEPOSIT_SHARE = 0.6      # deposit per listing as a share of the vendor price; 0.6 is the 48-hour rate, the highest
DEFAULT_SALE_RATE = 0.2  # used when TSM has no sale rate for the item
FALLING = -0.15          # a trend at or below this is a warning
DISAGREE = 3.0           # sources further apart than this factor disagree


@dataclass
class Assessment:
    realm_sold_per_day: float | None
    buy_cap: int
    sale_chance: float          # chance one unit sells within SELL_TRIES listings
    vendor: int | None          # vendor sell price, copper
    deposit_loss: float         # expected deposits lost per unit, copper
    confidence: str             # "high", "medium" or "low"
    reasons: list[str] = field(default_factory=list)
    trend_24h: float | None = None
    trend_7d: float | None = None
    warning: str | None = None

    def unit_value(self, net: float, cost: float) -> float:
        """Expected profit of one unit bought at `cost` and relisted to earn `net` after the AH cut."""
        return self.sale_chance * (net - cost) - self.deposit_loss


def assess(key: str, sell_price: int, ours_per_day: float | None, tk: dict | None,
           sale_rate: float | None) -> Assessment:
    reasons: list[str] = []
    plain = ":" not in key  # tk.gg is per item ID, so for random-stat versions it mixes all versions
    tk_per_day = tk.get("sold_per_day") if tk and plain else None
    found = [v for v in (ours_per_day, tk_per_day) if v is not None]
    realm = min(found) if found else None

    disagree = False
    if ours_per_day is not None and tk_per_day is not None:
        hi, lo = max(ours_per_day, tk_per_day), min(ours_per_day, tk_per_day)
        if hi >= 1 and (lo == 0 or hi / lo > DISAGREE):
            disagree = True
            reasons.append(f"sources disagree: ours {ours_per_day:.1f}/day, tk.gg {tk_per_day:.1f}/day")
    if realm is None:
        reasons.append("no sales data for this realm")
    elif realm < 0.5:
        reasons.append(f"sells about {realm:.1f} a day")

    cap = max(1, math.floor((realm or 0) * DAYS_OF_SALES))
    r = sale_rate if sale_rate is not None else DEFAULT_SALE_RATE
    r = min(max(r, 0.0), 1.0)
    if sale_rate is None:
        reasons.append("no TSM sale rate")
    elif sale_rate < 0.08:
        reasons.append(f"only {sale_rate:.0%} of auctions sell (TSM)")
    chance = 1 - (1 - r) ** SELL_TRIES
    tries = sum((1 - r) ** k for k in range(SELL_TRIES))   # expected listings per unit
    vendor = tk.get("vendor") if tk else None
    deposit_loss = DEPOSIT_SHARE * (vendor or 0) * max(tries - chance, 0)

    # The cap already uses the lower source, so disagreement only rules out "high"; it makes a flip "low" when
    # the lower source says the item barely sells.
    if realm is None or realm < 0.5 or (sale_rate is not None and sale_rate < 0.08):
        conf = "low"
    elif (not disagree and ours_per_day is not None and tk_per_day is not None and realm >= 2
          and sale_rate is not None and sale_rate >= 0.25):
        conf = "high"
    else:
        conf = "medium"
        if ours_per_day is None or tk_per_day is None:
            reasons.append("only one sales source")

    a = Assessment(realm, cap, chance, vendor, deposit_loss, conf, reasons)
    if tk:
        med, o24, o7 = tk.get("median"), tk.get("open24"), tk.get("open7d")
        if med and o24:
            a.trend_24h = med / o24 - 1
        if med and o7:
            a.trend_7d = med / o7 - 1
        if (a.trend_7d is not None and a.trend_7d <= FALLING) or (a.trend_24h is not None and a.trend_24h <= FALLING):
            worst = min(t for t in (a.trend_24h, a.trend_7d) if t is not None)
            a.warning = f"price falling ({worst:.0%})"
        elif plain and med and sell_price > 1.25 * med:   # tk.gg's median mixes random-stat versions
            a.warning = f"relist is {sell_price / med - 1:.0%} above the 24-hour median"
        if not plain and a.warning:
            a.warning += ", all random-stat versions"
    return a


def cheapest_cost(levels: list[tuple[int, int]], units: int) -> int:
    """Copper to buy the `units` cheapest units of a book."""
    left, total = units, 0
    for price, qty in levels:
        take = min(qty, left)
        total += take * price
        left -= take
        if not left:
            break
    return total
