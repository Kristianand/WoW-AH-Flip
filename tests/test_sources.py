import unittest

from wowah import db, sources
from wowah.market import build_books
from tests.test_db import listing


class SalesRuleTest(unittest.TestCase):
    def test_vanished_above_a_cheaper_survivor_is_a_cancel_not_a_sale(self):
        prev = [listing(1, "5", 100), listing(2, "5", 500), listing(3, "5", 200)]
        cur = [listing(3, "5", 200)]          # 1 (cheaper than survivor) sold; 2 (pricier) was pulled
        self.assertEqual(dict(db.sales_between(prev, cur)), {"5": [(100, 1)]})

    def test_partly_bought_counts_whatever_time_is_left(self):
        prev = [listing(1, "5", 100, 10, "SHORT")]
        cur = [listing(1, "5", 100, 4, "SHORT")]
        self.assertEqual(dict(db.sales_between(prev, cur)), {"5": [(100, 6)]})

    def test_all_gone_counts_unless_far_above_the_usual_price(self):
        prev = [listing(1, "5", 100), listing(2, "5", 1000)]
        self.assertEqual(dict(db.sales_between(prev, [], {"5": 120})), {"5": [(100, 1)]})
        self.assertEqual(dict(db.sales_between(prev, [])), {"5": [(100, 1), (1000, 1)]})


class SourcesTest(unittest.TestCase):
    def test_compare_by_key_and_by_item_id(self):
        books = build_books([listing(1, "5", 100, 2), listing(2, "5:7", 90), listing(3, "6", 50)])
        um = {"5": {"minp": 100, "qty": 2}, "5:7": {"minp": 90, "qty": 1}, "6": {"minp": 51, "qty": 1}}
        self.assertEqual(sources.compare(books, um, "minp", "qty"), (3, 2, 3))
        tk = {5: {"ask": 90, "listed": 3}, 6: {"ask": 50, "listed": 1}}
        self.assertEqual(sources.compare(books, tk, "ask", "listed", by_id=True), (2, 2, 2))

    def test_blend_fills_plain_items_until_our_history_is_long_enough(self):
        ours = {"5": {"sold_per_day": 2.0, "price": 100, "days": 0.5}}
        tk = {5: {"sold_per_day": 30.0, "avg_sale": 95}, 6: {"sold_per_day": None, "avg_sale": None}}
        out = sources.blend(ours, tk)
        self.assertEqual((out["5"]["sold_per_day"], out["5"]["price"]), (30.0, 95))
        self.assertNotIn("6", out)
        ours["5"]["days"] = 4
        self.assertEqual(sources.blend(ours, tk)["5"]["sold_per_day"], 2.0)


    def test_item_info_names_umbral_ids_from_tk_and_fills_unknowns(self):
        um = {"1": {"item_id": 1, "cls": 4, "sub": 1, "inv": 5, "q": 1, "ilvl": 10, "req": 5, "name": "Shirt"},
              "1:7": {"item_id": 1, "cls": 4, "sub": 1, "inv": 5, "q": 1, "ilvl": 10, "req": 5, "name": "Shirt"},
              "2": {"item_id": 2, "cls": 4, "sub": 1, "inv": 16, "q": 2, "ilvl": 20, "req": 15, "name": "Cloak"},
              "3": {"item_id": 3, "cls": 4, "sub": 1, "inv": 7, "q": 2, "ilvl": 20, "req": 15, "name": None},
              "4": {"item_id": 4, "cls": 7, "sub": 5, "inv": 0, "q": 1, "ilvl": 1, "req": 0, "name": "Cloth"}}
        tk = {1: {"cls": "Armor", "sub": "Cloth"}, 2: {"cls": "Armor", "sub": "Cloth"},
              3: {"cls": "Unknown", "sub": None, "name": "Pants"}, 5: {"cls": "Recipe", "sub": "Cooking", "q": "COMMON"}}
        info, names, chk = sources.item_info(tk, um)
        self.assertEqual(names, {(4, 1): ("Armor", "Cloth")})
        self.assertEqual((info[3]["class"], info[3]["subclass"], info[3]["name"]), ("Armor", "Cloth", "Pants"))
        self.assertIsNone(info[4]["class"])           # no pair seen in both sources yet
        self.assertEqual(info[5]["class"], "Recipe")  # tk.gg only
        self.assertEqual(info[2]["quality"], "UNCOMMON")
        self.assertEqual(chk, {"compared": 2, "conflicts": 0, "pairs": 1})
        info, _, _ = sources.item_info(tk, um, {(7, 5): ("Trade Goods", "Cloth")})
        self.assertEqual(info[4]["class"], "Trade Goods")  # from the stored table


if __name__ == "__main__":
    unittest.main()
