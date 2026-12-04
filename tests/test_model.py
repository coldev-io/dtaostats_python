import unittest

from dtaostats.model import Pool, block_emission, dereg_excess, emission_shares, equilibrium, gate_bar


def view(netuid, price, burned=0.0, emits=True, enabled=True):
    return {"netuid": netuid, "emits": emits, "emission_enabled": enabled, "miner_burned": burned, "moving_price_used": price}


class ModelTest(unittest.TestCase):
    def test_emission_halves_at_each_halving_point(self):
        self.assertEqual(block_emission(5_000_000), 1.0)
        self.assertEqual(block_emission(10_600_000), 0.5)
        self.assertEqual(block_emission(15_800_000), 0.25)
        self.assertEqual(block_emission(21_000_000), 0.0)

    def test_injection_keeps_price_and_swaps_follow_the_curve(self):
        pool = Pool(1_000.0, 10.0, 0.5)
        self.assertTrue(pool.inject(1.0, 300.0))
        self.assertAlmostEqual(pool.price(), 0.01, places=15)
        tao = Pool(1_000.0, 10.0).sell(1_000.0, fee=0.0)
        self.assertAlmostEqual(tao, 5.0, places=12)
        self.assertFalse(Pool(1_000.0, 10.0).inject(0.0, 1e9))  # weights would leave [0.01, 0.99]

    def test_gate_bar_rank_and_quantile_modes(self):
        shares = [0.5, 0.3, 0.15, 0.05]
        self.assertEqual(gate_bar(shares, 2, 0.0), 0.3)
        self.assertEqual(gate_bar(shares, 9, 0.0), 0.05)
        self.assertEqual(gate_bar(shares, 0, 0.75), 0.3)

    def test_shares_follow_prices_burn_and_the_gate(self):
        shares, bar = emission_shares([view(1, 2.0), view(2, 1.0), view(3, 1.0, emits=False)], 0.0, 3.0, True, 1, 0.0)
        self.assertEqual(set(shares), {1, 2})
        self.assertAlmostEqual(sum(shares.values()), 1.0)
        self.assertGreater(shares[1], 2 * shares[2])  # the gate favours the larger share
        self.assertAlmostEqual(bar, 2 / 3)
        burned, _ = emission_shares([view(1, 1.0, burned=1.0), view(2, 1.0)], 0.0, 3.0, False, 0, 0.61)
        self.assertEqual(burned[1], 0.0)

    def test_dissolution_math_matches_closed_forms(self):
        pool = Pool(4_000.0, 10_000.0)
        self.assertAlmostEqual(dereg_excess(pool, 1_000.0), 10_000 * (3_000 / 5_000) ** 2, places=5)
        alpha, tao, price = equilibrium(Pool(1_000.0, 10.0), 3_000.0, False)
        self.assertAlmostEqual(alpha, 1_000.0)
        self.assertAlmostEqual(price, (10.0 - tao) / (3_000.0 - alpha))


if __name__ == "__main__":
    unittest.main()
