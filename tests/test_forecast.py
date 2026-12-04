"""The float forecast follows the exact block hook; the scenarios behave."""
import unittest

from dtaostats import exact, forecast

from .helpers import snapshot


class Forecast(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = snapshot(9651270)

    def test_float_model_follows_the_exact_model_over_360_blocks(self):
        # No selling and no epoch payouts on either side (gamma conversion switched off in
        # the exact model; Yuma's payouts it does not run).
        import copy
        st = copy.deepcopy(self.snap)
        st["globals"]["gamma_enabled"] = False
        sim = forecast.Sim(st, root_sell=0.0, epoch_effects=False)
        for _ in range(360):
            st = exact.block_step(st)["state"]
            sim.step(1)
        worst_price = worst_mp = 0.0
        for n in sim.netuids:
            s = st["subnets"][n]
            pe = exact.current_price(s) / 2**64
            if pe:
                worst_price = max(worst_price, abs(sim.price(sim.idx[n]) / pe - 1))
            if s["moving_price"] > 0:
                worst_mp = max(worst_mp, abs(sim.m[sim.idx[n]] / (s["moving_price"] / 2**32) - 1))
        self.assertLess(worst_price, 1e-9)
        self.assertLess(worst_mp, 1e-12)  # the I96F32 floor of each block is reproduced
        self.assertAlmostEqual(sim.bar, st["globals"]["gate_bar"] / 2**64, places=15)
        self.assertEqual(sim.issuance, float(st["globals"]["total_issuance"]))

    def test_horizons_and_steps(self):
        r1 = forecast.run(self.snap, [720], step=1)
        r10 = forecast.run(self.snap, [720], step=10)
        p0 = r1["prices"][0]
        for n in p0:
            d1 = 1 - r1["prices"][720][n] / p0[n]
            d10 = 1 - r10["prices"][720][n] / p0[n]
            self.assertLess(abs(d1 - d10), 2e-3, n)

    def test_selling_scenarios_are_ordered(self):
        h = 3600
        none = forecast.run(self.snap, [h], step=5, root_sell=0.0)["prices"][h]
        root = forecast.run(self.snap, [h], step=5, root_sell=1.0)
        both = forecast.run(self.snap, [h], step=5, root_sell=1.0, miner_sell=True)
        self.assertGreater(root["root_sold_tao"], 0)
        self.assertGreater(both["miner_sold_tao"], 0)
        lower = sum(1 for n in none if root["prices"][h][n] < none[n])
        self.assertGreater(lower, 0.8 * len(none))
        lower2 = sum(1 for n in none if both["prices"][h][n] <= root["prices"][h][n])
        self.assertGreater(lower2, 0.8 * len(none))

    def test_emission_for_issuance_matches_the_exact_halving(self):
        for iss in (0, 5e15, 10.6e15, 11.79e15, 16e15, 19e15):
            self.assertEqual(forecast.emission_for_issuance(iss), exact.block_emission_for_issuance(int(iss)))


if __name__ == "__main__":
    unittest.main()
