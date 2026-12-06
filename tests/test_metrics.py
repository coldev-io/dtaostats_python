import math
import unittest

from dtaostats import metrics
from dtaostats.simulate import HORIZONS, SCENARIOS, Simulator
from tests.helpers import snapshot, subnet


class PoolMetricTest(unittest.TestCase):
    def test_equilibrium_matches_constant_product_formula(self):
        # Pool with more alpha held than in the pool: holders sell (H - x)/2.
        s = subnet(1, tao_in=21_668.6, alpha_in=1_548_700, alpha_out=4_182_297,
                   alpha_burned=1_088_464)
        e = metrics.equilibrium(s)
        self.assertEqual(e["action"], "sell")
        self.assertAlmostEqual(e["alpha"], (s.alpha_held - s.alpha_in) / 2, places=6)
        k = s.tao_in * s.alpha_in
        new_alpha = s.alpha_in + e["alpha"]
        self.assertAlmostEqual(e["tao"], s.tao_in - k / new_alpha, places=6)
        self.assertAlmostEqual(e["price"], k / new_alpha**2, places=12)

    def test_dereg_excess_closed_form_for_legacy_subnets(self):
        snap = snapshot(subnet(1, registered_at=5_000_000, tao_in=5_000, alpha_in=3_000_000,
                               alpha_out=2_000_000, alpha_burned=500_000))
        s = snap.subnets[1]
        x, y, h = s.alpha_in, s.tao_in, s.alpha_held
        expected = y * ((x - h) / (x + h)) ** 2
        self.assertAlmostEqual(metrics.dereg_excess(snap, s), expected, delta=expected * 1e-6)

    def test_dereg_excess_is_zero_for_unfavorable_subnets(self):
        snap = snapshot(subnet(1, registered_at=9_000_000 - 1000, tao_in=5_000, alpha_in=3_000_000,
                               alpha_out=2_000_000, alpha_burned=500_000))
        self.assertEqual(metrics.dereg_excess(snap, snap.subnets[1]), 0.0)

    def test_liquidation_price_rules(self):
        legacy = subnet(1, registered_at=5_000_000)
        newer = subnet(2, registered_at=8_500_000)
        snap = snapshot(legacy, newer)
        self.assertAlmostEqual(metrics.liquidation_price(snap, legacy), legacy.tao_in / legacy.alpha_held)
        self.assertAlmostEqual(metrics.liquidation_price(snap, newer),
                               newer.tao_in / (newer.alpha_in + newer.alpha_held))

    def test_locked_tao_is_what_remains_after_holders_sell(self):
        s = subnet(1, alpha_protocol=200_000)
        free = s.alpha_held - s.alpha_protocol
        self.assertAlmostEqual(metrics.sell_out(s, free), s.tao_in * free / (s.alpha_in + free))
        self.assertEqual(metrics.buy_cost(s, s.alpha_in), math.inf)


class DeregTest(unittest.TestCase):
    def test_markers_and_prune_order(self):
        snap = snapshot(
            subnet(1, registered_at=1_000_000, moving_price=0.002),      # old, cheapest
            subnet(2, registered_at=8_000_000, moving_price=0.003),      # legacy, < 1 year
            subnet(3, registered_at=8_900_000, moving_price=0.001),      # unfavorable, immune
            block=9_000_000,
        )
        self.assertEqual(metrics.next_to_prune(snap), 1)   # 3 is cheaper but immune
        st = {n: metrics.dereg_status(snap, s, 1) for n, s in snap.subnets.items()}
        self.assertEqual((st[1]["status"], st[1]["next"]), (None, True))
        self.assertEqual(st[2]["status"], "young")
        self.assertEqual(st[3]["status"], "unfavorable")
        self.assertAlmostEqual(st[3]["immune_days_left"], (8_900_000 + 432_000 - 9_000_000) / 7200)


class ComputeTest(unittest.TestCase):
    def test_rows_and_totals(self):
        snap = snapshot(subnet(1, moving_price=0.02), subnet(2, moving_price=0.01))
        sim = Simulator(snap)
        samples = (0, *HORIZONS.values())
        traces, first = {}, None
        for sc in SCENARIOS:
            traces[sc], f = sim.run(28 * 7200, 100, samples, sc)
            first = first or f
        res = metrics.compute(snap, sim, traces, first)
        self.assertEqual([r["netuid"] for r in res.rows], [1, 2])
        row = res.rows[0]
        self.assertGreater(row["yield"]["four_weeks"], row["yield"]["week"])
        self.assertAlmostEqual(row["yield"]["year"], row["yield"]["four_weeks"] * 365.25 / 28)
        self.assertLessEqual(row["est_yield_4w"], row["net_yield_4w"] + 1e-9)
        self.assertAlmostEqual(res.totals["emission_per_block"], 0.5)  # issuance past 10.5M τ
        self.assertIn("locked_increase_per_block", res.totals)


if __name__ == "__main__":
    unittest.main()


class HorizonsTest(unittest.TestCase):
    def test_names_follow_the_page(self):
        from dtaostats.simulate import horizons
        h = horizons([28, 1, 3, 7, 7])
        self.assertEqual(list(h), ["day", "3d", "week", "four_weeks"])
        self.assertEqual(h["3d"], 3 * 7200)

    def test_custom_horizons_without_four_weeks(self):
        from dtaostats.simulate import horizons
        snap = snapshot(subnet(1, moving_price=0.02), subnet(2, moving_price=0.01))
        sim = Simulator(snap)
        h = horizons([1, 3])
        traces, first = {}, None
        for sc in SCENARIOS:
            traces[sc], f = sim.run(max(h.values()), 200, (0, *h.values()), sc)
            first = first or f
        row = metrics.compute(snap, sim, traces, first, h).rows[0]
        self.assertEqual(set(row["yield"]), {"day", "3d", "year"})
        self.assertIsNone(row["yield"]["year"])
        self.assertIsNone(row["net_yield_4w"])
