import unittest

from wowah.api import item_key, normalise
from wowah.market import build_books, find_cross, find_snipes, market_value


def listing(key, price, qty=1):
    return {"key": key, "item_id": int(key.split(":")[0]), "unit_price": price, "quantity": qty}


class MarketTest(unittest.TestCase):
    def test_item_key_includes_sorted_bonus_lists(self):
        self.assertEqual(item_key({"id": 5}), "5")
        self.assertEqual(item_key({"id": 5, "bonus_lists": [9, 2]}), "5:2,9")

    def test_normalise_splits_buyout_and_skips_bid_only(self):
        out = normalise([{"item": {"id": 1}, "buyout": 300, "quantity": 3},
                         {"item": {"id": 2}, "bid": 50, "quantity": 1}],
                        [{"item": {"id": 3}, "unit_price": 7, "quantity": 20}])
        self.assertEqual([(a["key"], a["unit_price"], a["quantity"]) for a in out], [("1", 100, 3), ("3", 7, 20)])

    def test_market_value_ignores_one_cheap_listing(self):
        self.assertEqual(market_value([(10, 1), (100, 5), (110, 4)]), 100)

    def test_snipe_buys_underpriced_and_relists_under_next_floor(self):
        books = build_books([listing("7", 50), listing("7", 100, 3), listing("7", 105, 3)])
        [flip] = find_snipes(books, 113, cut=0.05, min_margin=0.1, min_remaining=3)
        self.assertEqual((flip.units, flip.cost, flip.sell_price), (1, 50, 99))
        self.assertEqual(flip.profit, int(99 * 0.95 - 50))

    def test_huge_return_on_thin_listing_is_dropped(self):
        # One cheap listing under five silly asking prices: not a real flip.
        thin = build_books([listing("9", 100)] + [listing("9", 12_000_000) for _ in range(5)])
        self.assertEqual(find_snipes(thin, 113, 0.05, 0.1, 3), [])
        # The same gap with deep supply behind it is kept.
        deep = build_books([listing("9", 100)] + [listing("9", 1_000) for _ in range(25)])
        self.assertEqual(len(find_snipes(deep, 113, 0.05, 0.1, 3)), 1)

    def test_no_snipe_without_gap(self):
        books = build_books([listing("7", 100), listing("7", 101, 5)])
        self.assertEqual(find_snipes(books, 113, 0.05, 0.1, 3), [])

    def test_cross_caps_units_at_half_destination_supply(self):
        buy = build_books([listing("8", 10, 100)])
        sell = build_books([listing("8", 50, 4)])
        [flip] = find_cross(buy, sell, 116, 113, sell_cut=0.05, min_margin=0.1, min_dest_supply=3)
        self.assertEqual((flip.units, flip.sell_price), (2, 49))


if __name__ == "__main__":
    unittest.main()
