import unittest

from wowah.market import Book
from wowah.vendor import find_vendor_flips


class VendorTest(unittest.TestCase):
    def test_listings_below_vendor_price_are_flips(self):
        books = {"5": Book("5", 5, [(40, 2), (90, 1), (150, 3)]), "6": Book("6", 6, [(10, 1)])}
        flips = find_vendor_flips(books, {5: 100, 6: None})
        self.assertEqual(len(flips), 1)
        f = flips[0]
        self.assertEqual((f.units, f.cost, f.max_price, f.profit), (3, 170, 90, 130))

    def test_tiny_profits_are_skipped(self):
        self.assertEqual(find_vendor_flips({"5": Book("5", 5, [(99, 1)])}, {5: 100}), [])
