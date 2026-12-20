"""Vendor flips: listings priced below what a vendor pays for the item. Buy them and sell to any vendor."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class VendorFlip:
    key: str
    item_id: int
    units: int          # units listed below the vendor price
    cost: int           # copper to buy them all
    vendor: int         # copper a vendor pays per unit
    max_price: int      # highest unit price among them

    @property
    def profit(self) -> int:
        return self.vendor * self.units - self.cost


# Vendor prices checked in game. tk.gg's are right for the original Classic items but not always for items new
# in Forever (IDs above 200000): Essence of Anarchy shows 2g 50s there, the game pays 50s (checked 20 Dec 2026).
CONFIRMED = {273129: 5000}
NEW_ITEMS = 200000


def vendor_price(item_id: int, tk: int | None, blizzard: int | None) -> int | None:
    """The vendor price to trust: confirmed in game, else Blizzard's Forever data, else tk.gg's for original
    Classic items. New Forever items without a confirmed price are left out."""
    if item_id in CONFIRMED:
        return CONFIRMED[item_id]
    if item_id > NEW_ITEMS:
        return None
    return blizzard or tk


def find_vendor_flips(books: dict, vendor_prices: dict[int, int | None], min_profit: int = 500,
                      min_margin: float = 0.05) -> list[VendorFlip]:
    """Every item with listings below its vendor price, most profit first. Prices in copper. Skips flips under
    min_profit copper or under min_margin of what they cost: 1 copper a unit isn't worth the gold tied up."""
    out = []
    for key, book in books.items():
        vendor = vendor_prices.get(book.item_id)
        if not vendor:
            continue
        cheap = [(p, q) for p, q in book.levels if p < vendor]
        if not cheap:
            continue
        f = VendorFlip(key, book.item_id, sum(q for _, q in cheap), sum(p * q for p, q in cheap), vendor,
                       max(p for p, _ in cheap))
        if f.profit >= min_profit and f.profit >= min_margin * f.cost:
            out.append(f)
    return sorted(out, key=lambda f: -f.profit)
