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


def find_vendor_flips(books: dict, vendor_prices: dict[int, int | None], min_profit: int = 50) -> list[VendorFlip]:
    """Every item with listings below its vendor price, most profit first. Prices in copper."""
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
        if f.profit >= min_profit:
            out.append(f)
    return sorted(out, key=lambda f: -f.profit)
