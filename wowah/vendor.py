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


# Vendor prices checked in game (20 Dec 2026). tk.gg's vendor prices are often wrong in Forever: Essence of
# Anarchy shows 2g 50s there and Eidolon Talisman 2g 88s 53c, the game pays 50s and 1g 89s 49c.
CONFIRMED = {273129: 5000, 18340: 18949, 4057: 4032, 15765: 7500}


def vendor_price(item_id: int, tk: int | None, blizzard: int | None) -> int | None:
    """The vendor price to trust: confirmed in game, else Blizzard's Forever item data. tk.gg's price alone is
    not trusted, so items without either are left out."""
    if item_id in CONFIRMED:
        return CONFIRMED[item_id]
    return blizzard or None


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
