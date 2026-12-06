import unittest

import numpy as np

from dtaostats import simulate as sim
from tests.helpers import snapshot, subnet


class PoolMathTest(unittest.TestCase):
    def test_halving(self):
        e = sim.halving_emission(np.array([0, 10.49e6, 10.5e6, 15.75e6, 21e6]), 21e6)
        np.testing.assert_allclose(e, [1, 1, 0.5, 0.25, 0])

    def test_constant_product_at_half_weight(self):
        y, x, wq = np.array([100.0]), np.array([10_000.0]), np.array([0.5])
        out = sim.buy(y, x, wq, np.array([10.0]))
        np.testing.assert_allclose(out, 10_000 * 10 / 110)

    def test_buy_then_sell_round_trips(self):
        y, x, wq = np.array([500.0]), np.array([80_000.0]), np.array([0.3])
        got = sim.buy(y, x, wq, np.array([25.0]))
        back = sim.sell(y + 25, x - got, wq, got)
        np.testing.assert_allclose(back, 25.0, rtol=1e-12)

    def test_injection_keeps_price(self):
        y, x, wq = np.array([500.0, 10.0]), np.array([80_000.0, 2_000.0]), np.array([0.5, 0.5])
        before = sim.spot(y, x, wq)
        t, a = sim.Simulator._inject(y, x, wq, np.array([3.0, 0.0]), np.array([100.0, 5.0]))
        np.testing.assert_allclose(sim.spot(y + t, x + a, wq), before, rtol=1e-12)
        self.assertTrue(np.all((wq > 0.01) & (wq < 0.99)))

    def test_injection_parks_what_would_break_the_weight_bounds(self):
        y, x, wq = np.array([1.0]), np.array([100.0]), np.array([0.5])
        t, a = sim.Simulator._inject(y, x, wq, np.array([0.0]), np.array([1e6]))
        self.assertEqual(float(a[0]), 0.0)
        self.assertEqual(float(wq[0]), 0.5)

    def test_gate(self):
        shares = np.array([0.5, 0.3, 0.15, 0.05])
        np.testing.assert_array_equal(sim.gate(shares, 0.0, 3.0), shares)
        gated = sim.gate(shares, 0.15, 3.0)
        self.assertAlmostEqual(gated.sum(), 1.0)
        self.assertLess(gated[3], shares[3])     # below the bar loses share
        self.assertGreater(gated[0], shares[0])  # well above gains after renormalising
        self.assertEqual(sim.gate_bar(shares, 2, 0.75), 0.3)
        self.assertEqual(sim.gate_bar(shares, 9, 0.75), 0.05)
        self.assertEqual(sim.gate_bar(shares, 0, 0.75), 0.3)


class SimulationTest(unittest.TestCase):
    def setUp(self):
        self.snap = snapshot(
            subnet(1, moving_price=0.02, tao_in=50_000, alpha_in=2_400_000, alpha_out=6_000_000),
            subnet(2, moving_price=0.01, registered_at=8_900_000),
            subnet(3, moving_price=0.005, miner_burned=1.0, tao_in=1_000, alpha_in=200_000),
            subnet(4, moving_price=0.004, gamma=[(1, 0.1)], tao_in=800, alpha_in=200_000),
        )
        self.snap.subnets[1].gamma_enabled = True

    def test_root_dividends_recycled_when_moving_prices_sum_to_one_or_less(self):
        _, first = sim.Simulator(self.snap).run(20, 20)
        self.assertFalse(first.root_paid)
        self.assertTrue(np.all(first.burned_alpha >= first.root_alpha))

    def test_prices_only_rise_without_gamma_sources_while_root_is_not_paid(self):
        # The fixture's moving prices sum to 1 or less: root is not paid, so
        # there are no root dividends to sell.
        s = sim.Simulator(self.snap)
        trace, first = s.run(7200, 20, (0, 7200))
        p0, p1 = trace.price
        for n in (1, 2, 3):
            self.assertGreaterEqual(p1[s.index[n]], p0[s.index[n]] * (1 - 1e-12))
        self.assertEqual(first.tao_emission[s.index[3]], 0.0)  # 100 % miner burn: no TAO
        self.assertAlmostEqual(first.tao_emission.sum(), first.emission)

    def test_gamma_moves_value_from_source_to_target(self):
        with_gamma = sim.Simulator(self.snap).run(7200, 20, (7200,))[0].price[0]
        self.snap.subnets[4].gamma = []
        without = sim.Simulator(self.snap)
        plain = without.run(7200, 20, (7200,))[0].price[0]
        self.assertLess(with_gamma[without.index[4]], plain[without.index[4]])
        self.assertGreater(with_gamma[without.index[1]], plain[without.index[1]])

    def test_step_size_barely_matters(self):
        s = sim.Simulator(self.snap)
        fine, _ = s.run(4000, 1, (4000,))
        coarse, _ = s.run(4000, 20, (4000,))
        np.testing.assert_allclose(coarse.price[0], fine.price[0], rtol=1e-4)
        np.testing.assert_allclose(coarse.staker_growth[0], fine.staker_growth[0], rtol=1e-3)

    def test_root_and_miner_selling_lower_prices(self):
        # Root dividends are only paid (and so can be sold) when the moving
        # prices of the emitting subnets sum to more than 1.
        for n, m in {1: 0.6, 2: 0.4, 3: 0.2, 4: 0.1}.items():
            self.snap.subnets[n].moving_price = m
        s = sim.Simulator(self.snap)
        nobody, _ = s.run(7200, 20, (7200,), "miners_hold", root_sell_share=0.0)
        root, _ = s.run(7200, 20, (7200,), "miners_hold")
        both, _ = s.run(7200, 20, (7200,), "miners_sell")
        miners, _ = s.run(7200, 20, (7200,), "miners_sell", root_sell_share=0.0)
        i = s.index[1]
        self.assertLess(root.price[0][i], nobody.price[0][i])
        self.assertLess(both.price[0][i], root.price[0][i])
        self.assertLess(both.price[0][i], miners.price[0][i])

    def test_unknown_scenario_is_refused(self):
        with self.assertRaises(ValueError):
            sim.Simulator(self.snap).run(20, 20, (20,), "no_trade")

    def test_longer_steps_after_the_first_day_hit_every_sample(self):
        s = sim.Simulator(self.snap)
        fine, _ = s.run(50400, 20, (0, 7200, 50400))
        mixed, _ = s.run(50400, 20, (0, 7200, 50400), step_long=100)
        self.assertEqual(mixed.blocks, [0, 7200, 50400])
        np.testing.assert_array_equal(mixed.price[1], fine.price[1])  # first day unchanged
        # the fixture's pools are tiny, so coarse steps show more than on mainnet
        np.testing.assert_allclose(mixed.price[2], fine.price[2], rtol=3e-3)
        odd, _ = s.run(10000, 20, (0, 9999), step_long=700)
        self.assertEqual(odd.blocks, [0, 9999])

    def test_run_does_not_mutate_initial_state(self):
        s = sim.Simulator(self.snap)
        before = {k: v.copy() for k, v in s.state0.items()}
        s.run(400, 20)
        for k, v in before.items():
            np.testing.assert_array_equal(s.state0[k], v)

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            sim.Simulator(self.snap).run(20, 20, scenario="panic")


if __name__ == "__main__":
    unittest.main()
