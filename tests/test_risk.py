import unittest

from wowah import risk


class RiskTest(unittest.TestCase):
    def test_sources_that_disagree_give_low_confidence_and_a_small_cap(self):
        a = risk.assess("14128", 28000, 68.6, {"sold_per_day": 0.0, "vendor": 500}, 0.10)
        self.assertEqual(a.confidence, "low")
        self.assertEqual(a.buy_cap, 1)                       # the lower source says it doesn't sell
        self.assertIn("sources disagree", a.reasons[0])

    def test_busy_item_both_sources_agree_is_high_and_capped_at_two_days(self):
        a = risk.assess("2589", 100, 40.0, {"sold_per_day": 30.0, "vendor": 10}, 0.5)
        self.assertEqual((a.confidence, a.buy_cap), ("high", 60))
        self.assertAlmostEqual(a.sale_chance, 1 - 0.5 ** 3)

    def test_expected_value_weighs_the_sale_chance_and_lost_deposits(self):
        a = risk.assess("7", 1000, 5.0, {"sold_per_day": 5.0, "vendor": 100}, 0.5)
        # chance 0.875; listings 1 + 0.5 + 0.25 = 1.75; deposits lost 0.6 * 100 * (1.75 - 0.875) = 52.5
        self.assertAlmostEqual(a.deposit_loss, 52.5)
        self.assertAlmostEqual(a.unit_value(950, 500), 0.875 * 450 - 52.5)

    def test_disagreeing_sources_that_both_say_it_sells_are_medium(self):
        a = risk.assess("7", 1000, 3.4, {"sold_per_day": 25.0}, 0.4)
        self.assertEqual((a.confidence, a.buy_cap), ("medium", 6))

    def test_falling_price_warns(self):
        a = risk.assess("7", 1000, 5.0, {"sold_per_day": 5.0, "median": 800, "open24": 900, "open7d": 1000}, 0.3)
        self.assertEqual(a.warning, "price falling (-20%)")
        self.assertAlmostEqual(a.trend_7d, -0.2)

    def test_cheapest_cost_takes_the_cheap_end(self):
        self.assertEqual(risk.cheapest_cost([(10, 2), (20, 5)], 3), 40)


if __name__ == "__main__":
    unittest.main()
