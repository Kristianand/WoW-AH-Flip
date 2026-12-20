import unittest

from wowah.market import Book
from wowah.vendor import find_vendor_flips, vendor_price


class VendorTest(unittest.TestCase):
    def test_listings_below_vendor_price_are_flips(self):
        books = {"5": Book("5", 5, [(40, 2), (90, 1), (150, 3)]), "6": Book("6", 6, [(10, 1)])}
        flips = find_vendor_flips(books, {5: 100, 6: None}, min_profit=50)
        self.assertEqual(len(flips), 1)
        f = flips[0]
        self.assertEqual((f.units, f.cost, f.max_price, f.profit), (3, 170, 90, 130))

    def test_tiny_profits_are_skipped(self):
        self.assertEqual(find_vendor_flips({"5": Book("5", 5, [(99, 1)])}, {5: 100}), [])

    def test_thin_margins_are_skipped(self):
        book = {"5": Book("5", 5, [(9900, 40)])}
        self.assertEqual(find_vendor_flips(book, {5: 10000}), [])
        self.assertEqual(len(find_vendor_flips(book, {5: 11000})), 1)

    def test_vendor_price_choice(self):
        self.assertEqual(vendor_price(273129, 25000, 25000), 5000)
        self.assertIsNone(vendor_price(273128, 25000, 25000))
        self.assertEqual(vendor_price(4057, 4032, None), 4032)
        self.assertEqual(vendor_price(4057, 4032, 4000), 4000)
