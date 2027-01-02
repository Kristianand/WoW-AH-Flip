import unittest

from wowah.guides import Market, Planner, chance


def recipe(i, out, reagents, t, src="known", learn=1, **kw):
    return {"id": i, "n": f"r{i}", "p": "X", "o": out, "q": 1, "r": reagents, "t": t, "src": src, "learn": learn, **kw}


class GuideTest(unittest.TestCase):
    def test_chance_falls_from_yellow_to_grey(self):
        t = [1, 130, 142, 155]
        self.assertEqual([chance(t, s) for s in (120, 130, 155)], [1, 1, 0])
        self.assertAlmostEqual(chance(t, 142), 0.52)

    def test_walks_up_the_listings_and_counts_missing_units_dear(self):
        m = Market({9: 5}, {1: [(10, 5), (20, 5)]}, {})
        self.assertEqual(m.total(1, 8), 5 * 10 + 3 * 20)
        self.assertEqual(m.total(1, 11), 150 + 40)
        self.assertEqual(m.total(9, 1000), 5000)
        self.assertEqual(m.total(2, 1), float("inf"))

    def test_fee_is_paid_only_when_it_saves_more(self):
        m = Market({}, {1: [(100, 10**6)], 2: [(10, 10**6)]}, {})
        dear = recipe(1, 11, [[1, 1]], [1, 400, 401, 402])
        for fee, want in ((20000, 2), (40000, 1)):
            cheap = recipe(2, 12, [[2, 1]], [1, 400, 401, 402], src="trainer", fee=fee)
            ev = Planner([dear, cheap], m, {}, False).solve()
            self.assertEqual({k + 1 for k in ev["points"]}, {want})

    def test_reuses_what_it_made_on_the_way(self):
        m = Market({}, {1: [(10, 10**6)], 2: [(50, 10**6)]}, {})
        part = recipe(1, 2, [[1, 1]], [1, 150, 151, 152])
        final = recipe(2, 3, [[2, 1]], [1, 400, 401, 402], learn=150)
        ev = Planner([part, final], m, {}, False).evaluate([0] * 149 + [1] * 150)
        self.assertEqual(ev["buy"], {1: 150})     # 149 parts are already made, one more is needed

    def test_never_plans_a_recipe_before_it_can_be_learned_or_once_grey(self):
        m = Market({}, {1: [(1000, 10**6)], 2: [(1, 10**6)]}, {})
        a = recipe(1, None, [[1, 1]], [1, 400, 401, 402])
        b = recipe(2, None, [[2, 1]], [100, 120, 130, 140], learn=100)
        pts = Planner([a, b], m, {}, False).solve()["points"]
        used = [s for s, k in enumerate(pts, 1) if k == 1]
        self.assertTrue(used and min(used) >= 100 and max(used) < 140)

    def test_no_route_without_prices(self):
        self.assertIsNone(Planner([recipe(1, None, [[7, 1]], [1, 400, 401, 402])], Market({}, {}, {}), {}, False).solve())


if __name__ == "__main__":
    unittest.main()
