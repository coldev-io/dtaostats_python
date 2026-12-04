"""The vectorized scenario forecast follows the exact block hook; scenarios behave."""
import unittest

import numpy as np

from dtaostats import exact, forecast_np
from dtaostats.forecast_np import Scenario

from .helpers import snapshot


class Forecast(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = snapshot(9651270)

    def test_follows_the_exact_model_over_360_blocks(self):
        # No selling, no epoch payouts (exact.py drains epochs without paying them out).
        import copy
        st = copy.deepcopy(self.snap)
        st["globals"]["gamma_enabled"] = False  # exact.py would convert gamma; Yuma it does not run
        sim = forecast_np.NpSim(st, [Scenario("hold", 0, 0, 0)], epoch_effects=False)
        for _ in range(360):
            st = exact.block_step(st)["state"]
            sim.step(1)
        p = sim.prices()
        worst_price = worst_mp = 0.0
        for n in sim.netuids:
            s = st["subnets"][n]
            pe = exact.current_price(s) / 2**64
            if pe:
                worst_price = max(worst_price, abs(p[0, sim.idx[n]] / pe - 1))
            if s["moving_price"] > 0:
                worst_mp = max(worst_mp, abs(sim.m[0, sim.idx[n]] / (s["moving_price"] / 2**32) - 1))
        self.assertLess(worst_price, 1e-9)
        self.assertLess(worst_mp, 1e-12)  # the I96F32 floor of each block is reproduced
        self.assertAlmostEqual(float(sim.bar[0]), st["globals"]["gate_bar"] / 2**64, places=15)
        self.assertEqual(sim.issuance, float(st["globals"]["total_issuance"]))

    def test_scenarios_in_one_array_equal_scenarios_run_alone(self):
        both = forecast_np.run(self.snap, [720], [Scenario("root", 1), Scenario("est", 1, 1)])
        alone = forecast_np.run(self.snap, [720], [Scenario("est", 1, 1)])
        for n, p in alone["prices"][720]["est"].items():
            self.assertEqual(p, both["prices"][720]["est"][n])

    def test_steps(self):
        sc = [Scenario("root", 1)]
        r1 = forecast_np.run(self.snap, [720], sc, step=1)
        r10 = forecast_np.run(self.snap, [720], sc, step=10)
        p0 = r1["prices"][0]["root"]
        for n in p0:
            d1 = 1 - r1["prices"][720]["root"][n] / p0[n]
            d10 = 1 - r10["prices"][720]["root"][n] / p0[n]
            self.assertLess(abs(d1 - d10), 2e-3, n)

    def test_more_selling_lower_prices(self):
        h = 3600
        sc = [Scenario("hold", 0), Scenario("root", 1), Scenario("est", 1, 1), Scenario("all", 1, 1, 1)]
        r = forecast_np.run(self.snap, [h], sc, step=5)
        p = r["prices"][h]
        n_all = len(p["hold"])
        for lo, hi in (("root", "hold"), ("est", "root"), ("all", "est")):
            lower = sum(1 for n in p["hold"] if p[lo][n] <= p[hi][n])
            self.assertGreater(lower, 0.8 * n_all, (lo, hi))
        self.assertGreater(r["sold_tao"]["root"]["root"], 0)
        self.assertEqual(r["sold_tao"]["hold"]["root"], 0)
        self.assertGreater(r["sold_tao"]["all"]["staker"], 0)

    def test_selling_every_block_versus_at_the_epoch(self):
        sc = [Scenario("root", 1)]
        a = forecast_np.run(self.snap, [1440], sc, sell_timing="epoch")
        b = forecast_np.run(self.snap, [1440], sc, sell_timing="block")
        self.assertGreater(a["sold_tao"]["root"]["root"], 0)
        self.assertGreater(b["sold_tao"]["root"]["root"], 0)
        self.assertNotEqual(a["prices"][1440]["root"], b["prices"][1440]["root"])

    def test_emission_for_issuance_matches_the_exact_halving(self):
        iss = np.array([0, 5e15, 10.6e15, 11.79e15, 16e15, 19e15])
        got = forecast_np.emission_for_issuance(iss)
        for x, g in zip(iss, got):
            self.assertEqual(g, exact.block_emission_for_issuance(int(x)))

    def test_parse_scenarios(self):
        s = forecast_np.parse_scenarios("root:1;est:1:1;hold:0;all:1:0.5:0.25")
        self.assertEqual([repr(x) for x in s], ["root:1:0:0", "est:1:1:0", "hold:0:0:0", "all:1:0.5:0.25"])
        for bad in ("root:2", "a b:1", "x:1;x:0", ""):
            with self.assertRaises(ValueError, msg=bad):
                forecast_np.parse_scenarios(bad)


if __name__ == "__main__":
    unittest.main()
