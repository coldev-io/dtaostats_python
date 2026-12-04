"""The block hook model against what the chain recorded (recorded consecutive blocks)."""
import unittest

from dtaostats import exact, verify

from .helpers import snapshot


class Replay(unittest.TestCase):
    def check_pair(self, block):
        before, after = snapshot(block - 1), snapshot(block)
        r = verify.compare(before, after)
        self.assertEqual(r["mismatches"], 0, r["details"][:5])
        return r

    def test_ordinary_block_matches_to_the_rao(self):
        r = self.check_pair(9651271)
        self.assertEqual(r["epochs"], [131])
        self.assertGreaterEqual(r["chain_buys"], 40)
        self.assertGreaterEqual(r["pool_compared"], 130)
        self.assertGreater(r["values_checked"], 3000)

    def test_gate_bar_refresh_block_matches(self):
        r = self.check_pair(9651240)
        self.assertTrue(r["gate_refresh"])
        self.assertEqual(r["per_field"]["EmissionGateBar"], [1, 0])

    def test_gamma_conversion_at_an_epoch_matches(self):
        # sn91's epoch converts its gamma share into sn51: a sale on sn91 within its 2%
        # floor, a buy and burn on sn51, priced by the TAO/USD feed
        r = self.check_pair(9651256)
        self.assertEqual(r["epochs"], [91])
        self.assertEqual([(g["netuid"], g["target"]) for g in r["gamma_conversions"]], [(91, 51)])
        self.assertEqual(r["per_field"]["fast_price"][1], 0)

    def test_a_wrong_model_is_caught(self):
        before, after = snapshot(9651270), snapshot(9651271)
        after["subnets"][1]["pending_validator"] += 1
        r = verify.compare(before, after)
        self.assertEqual(r["mismatches"], 1)
        self.assertEqual(r["details"][0]["field"], "pending_validator")

    def test_flows_add_up(self):
        rep = exact.block_step(snapshot(9651270))
        tao = sum(f["tao_injected"] + f["chain_buy_tao"] for f in rep["subnets"].values())
        # the block's 0.5 TAO goes into the pools, less rounding (at most a few rao per subnet)
        self.assertLessEqual(rep["emission"] - tao, 3 * len(rep["subnets"]))
        self.assertGreaterEqual(rep["emission"] - tao, 0)
        self.assertEqual(rep["emission"], 500_000_000)


if __name__ == "__main__":
    unittest.main()
