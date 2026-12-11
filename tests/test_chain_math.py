import unittest

import numpy as np

from dtaostats import chain as C


class EmissionTest(unittest.TestCase):
    def test_block_emission_halvings(self):
        # 1.0 below 10.5M, halving at 1/2, 3/4, 7/8 of the 21M supply; scalar and vector agree
        cases = [(0, 1.0), (11_781_000, 0.5), (10_499_999, 1.0), (10_500_000, 0.5),
                 (15_750_000, 0.25), (18_375_000, 0.125), (21_000_000, 0.0)]
        for issuance, expected in cases:
            self.assertEqual(C.block_emission_for_issuance(float(issuance)), expected, issuance)
        vec = C.block_emission_for_issuance(np.array([c[0] for c in cases], dtype=float))
        np.testing.assert_array_equal(vec, [c[1] for c in cases])

    def test_root_proportion_and_share(self):
        rp = C.root_proportion(1_000_000.0, 0.18, 180_000.0)
        self.assertAlmostEqual(float(rp), 0.5)
        v0 = C.DEFAULT_VALIDATOR_SHARE
        self.assertAlmostEqual(v0, 0.41, places=3)
        # root takes V0*rp off the validator slot, but never more than the slot itself
        self.assertAlmostEqual(float(C.root_emission_share(0.5, 0.5)), v0 * 0.5)
        self.assertAlmostEqual(float(C.root_emission_share(0.1, 0.9)), 0.1)

    def test_miner_burn_scaling(self):
        s = C.scale_by_miner_burn(np.array([0.5, 0.5]), np.array([1.0, 0.0]))
        np.testing.assert_allclose(s, [0.0, 1.0])
        # everything burned: fall back to price shares
        s = C.scale_by_miner_burn(np.array([0.25, 0.75]), np.array([1.0, 1.0]))
        np.testing.assert_allclose(s, [0.25, 0.75])

    def test_emission_gate(self):
        shares = np.array([0.4, 0.3, 0.2, 0.06, 0.04])
        self.assertEqual(C.emission_gate_bar(shares, rank=2, quantile=0.0), 0.3)
        self.assertEqual(C.emission_gate_bar(shares, rank=0, quantile=0.65), 0.3)
        gated = C.apply_emission_gate(shares, 0.2, 3.0)
        self.assertAlmostEqual(gated.sum(), 1.0)
        # a subnet exactly at the bar keeps half its weight before renormalising
        raw = shares / (1 + (0.2 / shares) ** 3)
        np.testing.assert_allclose(gated, raw / raw.sum())
        self.assertLess(gated[-1] / shares[-1], 0.02)   # far below the bar: ~cut off
        np.testing.assert_allclose(C.apply_emission_gate(shares, 0.0, 3.0), shares)

    def test_disabled_subnets_redistribute(self):
        out = C.redistribute_disabled(np.array([0.5, 0.25, 0.25]), np.array([True, False, True]))
        np.testing.assert_allclose(out, [2 / 3, 0.0, 1 / 3])

    def test_subnet_terms_cap_creates_chain_buy(self):
        # price 0.01: 0.5 TAO would need 50 alpha, but root_prop 0.2 * 1 alpha caps it at 0.2
        tao_in, alpha_in, excess = C.subnet_terms(np.array([0.5]), np.array([0.01]),
                                                  np.array([1.0]), np.array([0.2]))
        self.assertAlmostEqual(float(alpha_in[0]), 0.2)
        self.assertAlmostEqual(float(tao_in[0]), 0.002)
        self.assertAlmostEqual(float(excess[0]), 0.498)
        # uncapped: everything injected
        tao_in, alpha_in, excess = C.subnet_terms(np.array([0.001]), np.array([0.01]),
                                                  np.array([1.0]), np.array([0.2]))
        self.assertAlmostEqual(float(alpha_in[0]), 0.1)
        self.assertEqual(float(excess[0]), 0.0)

    def test_moving_price_steps_compose(self):
        one = C.update_moving_price(0.01, 0.02, 1e6, 201_600, 3e-4, steps=1)
        two = C.update_moving_price(one, 0.02, 1e6, 201_600, 3e-4, steps=1)
        np.testing.assert_allclose(C.update_moving_price(0.01, 0.02, 1e6, 201_600, 3e-4, steps=2), two)
        # spot fed into the EMA is clamped at 1.0
        self.assertLessEqual(C.update_moving_price(0.9, 5.0, 1e9, 1, 1.0), 1.0)

    def test_fast_price_half_life(self):
        # the gap to spot halves in BASKET_FAST_EMA_HALF_LIFE_BLOCKS (to first order)
        self.assertAlmostEqual(float(C.update_fast_price(2.0, 1.0, steps=C.FAST_EMA_HALF_LIFE)), 1.5, places=3)
        one = C.update_fast_price(2.0, 1.0)
        np.testing.assert_allclose(C.update_fast_price(one, 1.0), C.update_fast_price(2.0, 1.0, steps=2))

    def test_basket_admits(self):
        fast = np.array([1.0, 1.0])
        spot = np.array([1.0, 0.95])                  # subnet 2 is 5 % below its fast EMA
        root = np.array([100.0, 100.0, 100.0])
        queue = np.array([[1.0, 0.0], [0.5, 0.5], [1.0, 0.0]])
        holdings = np.array([[10.0, 0.0], [10.0, 0.0], [10.0, 10.0]])
        # 1: clean; 2: half the incoming value 5 % off (> 2 % budget);
        # 3: clean credit, but an out-of-band holding moves the NAV by ~0.4 % (> 0.1 %)
        np.testing.assert_array_equal(C.basket_admits(fast, spot, queue, holdings, root),
                                      [True, False, False])


class BalancerTest(unittest.TestCase):
    x, y = 1_000_000.0, 5_000.0

    def test_equal_weights_is_constant_product(self):
        dx = 50_000.0
        dy = C.tao_out_for_alpha(self.x, self.y, 0.5, dx)
        self.assertAlmostEqual(dy, self.y - self.x * self.y / (self.x + dx))
        self.assertAlmostEqual(C.balancer_price(self.x, self.y, 0.5), self.y / self.x)

    def test_buy_inverts_sell(self):
        for w in (0.2, 0.5, 0.8):
            dy = C.tao_out_for_alpha(self.x, self.y, w, 10_000.0)
            back = C.alpha_out_for_tao(self.x + 10_000.0, self.y - dy, w, dy)
            self.assertAlmostEqual(back, 10_000.0, places=6)

    def test_added_liquidity_keeps_price(self):
        for dx, dy in [(1000.0, 1.0), (1000.0, 50.0), (0.0, 3.0)]:
            w2 = C.weight_after_liquidity(self.x, self.y, 0.5, dx, dy)
            self.assertAlmostEqual(C.balancer_price(self.x + dx, self.y + dy, w2) /
                                   C.balancer_price(self.x, self.y, 0.5), 1.0, places=12)
        self.assertTrue(np.isnan(C.weight_after_liquidity(self.x, self.y, 0.5, 0.0, 1e9)))

    def test_equilibrium_price_equals_liquidation_price(self):
        for w in (0.3, 0.5, 0.7):
            held = 400_000.0
            x_eq, y_eq, p_eq = C.equilibrium(self.x, self.y, w, held)
            held_eq = self.x + held - x_eq
            self.assertAlmostEqual(p_eq / (y_eq / held_eq), 1.0, places=12)
            # reachable by a trade on the pool's invariant
            self.assertAlmostEqual(C.tao_out_for_alpha(x_eq, y_eq, w, self.x - x_eq), y_eq - self.y,
                                   places=6)


if __name__ == "__main__":
    unittest.main()
