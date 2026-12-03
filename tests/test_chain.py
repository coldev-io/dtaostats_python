"""The model against recorded chain data, with no node needed.

Block 9640283 is simulated from the state of block 9640282 and compared
with what the chain recorded, and so is block 9640454, in which the chain
converted two gamma shares. The figures for block 9640282 are compared
with what the previous dtaostats.io published for that block.
"""

import copy
import unittest

from dtaostats import metrics, verify
from dtaostats.simulate import SCENARIOS, Simulation

from .helpers import BLOCK, legacy, snapshot

CONVERSION = 9640454  # subnet 93's epoch: its gamma shares on subnets 28 and 53 are converted

EXACT = (
    "SubnetAlphaOutEmission",
    "SubnetMovingPrice",
    "PendingOwnerCut",
    "PendingServerEmission",
    "PendingValidatorEmission",
    "PendingRootAlphaDivs",
    "PendingGammaEmission",
    "LastEpochBlock",
)


class OneBlock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.check = verify.compare(snapshot(BLOCK), snapshot(BLOCK + 1))
        cls.rows = {row.item: row for row in cls.check.rows}

    def test_the_model_reproduces_the_block(self):
        self.assertTrue(self.check.ok, self.check.render())
        self.assertEqual(self.check.subnets, 132)

    def test_what_the_coinbase_recorded_is_matched_on_every_subnet(self):
        for item in verify.COINBASE:
            self.assertEqual(self.rows[item].compared, 132, item)
        for item in EXACT:
            self.assertEqual(self.rows[item].exact, 132, item)
        # The injections go through the chain's fixed-point gate and division: within one rao.
        for item in ("SubnetTaoInEmission", "SubnetAlphaInEmission", "SubnetExcessTao"):
            self.assertLessEqual(self.rows[item].max_diff, 1.0, item)
        self.assertEqual(self.rows["SubnetTaoInEmission"].exact, 132)

    def test_pools_are_matched_where_nobody_traded(self):
        self.assertGreater(self.rows["SubnetTAO"].compared, 100)
        for item in ("SubnetTAO", "SubnetAlphaIn", "SubnetProtocolAlpha"):
            self.assertLess(self.rows[item].max_relative, 1e-12, item)
        self.assertLess(self.rows["SwapBalancer"].max_relative, 1e-12)

    def test_summary_is_what_goes_into_a_document(self):
        summary = self.check.summary()
        self.assertEqual(summary["block"], BLOCK + 1)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["failed"], [])
        self.assertLessEqual(summary["max_diff"], 1.0)

    def test_a_wrong_model_is_caught(self):
        # Start from a state with a different gate bar: the emission split no longer matches.
        wrong = copy.deepcopy(snapshot(BLOCK))
        wrong.values["EmissionGateBar"] = wrong.values["EmissionGateBar"] * 101 // 100
        check = verify.compare(wrong, snapshot(BLOCK + 1))
        self.assertFalse(check.ok)
        self.assertIn("SubnetTaoInEmission", check.summary()["failed"])
        self.assertIn("over the limit", check.render())

    def test_a_window_adds_up_its_blocks(self):
        window = verify.merge([self.check, self.check])
        self.assertTrue(window.ok)
        self.assertEqual({row.item: row.compared for row in window.rows}["SubnetTaoInEmission"], 264)
        self.assertEqual(window.summary()["max_diff"], self.check.summary()["max_diff"])

    def test_the_table_names_the_block_and_the_verdict(self):
        lines = self.check.render().splitlines()
        self.assertEqual(lines[0], f"block {BLOCK + 1} simulated from the block before, 132 subnets")
        self.assertEqual(len(lines), 2 + len(verify.ITEMS) + 1)
        self.assertTrue(lines[-1].strip().startswith("OK"))
        self.assertIn("(not judged)", self.check.render())

    def test_only_the_next_block_can_be_compared(self):
        for before, after in ((BLOCK + 1, BLOCK), (BLOCK, BLOCK)):
            with self.assertRaises(ValueError):
                verify.compare(snapshot(before), snapshot(after))


class GammaConversion(unittest.TestCase):
    """The chain sells alpha of subnet 93, and buys and burns alpha of subnets 28 and 53 with the TAO."""

    @classmethod
    def setUpClass(cls):
        cls.before, cls.after = snapshot(CONVERSION - 1), snapshot(CONVERSION)

    def test_the_pools_of_all_three_subnets_are_reproduced_to_the_rao(self):
        simulation = Simulation(self.before, (SCENARIOS["hold"],))
        simulation.advance(1)
        model, volume = simulation.storage(), simulation.frame().volume[0]
        for netuid in (93, 28, 53):
            j, i = simulation.netuids.index(netuid), self.after.netuids.index(netuid)
            for item in ("SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut"):
                self.assertEqual(model[item][0, j], self.after.column(item)[i], f"sn{netuid} {item}")
            traded = self.after.column("SubnetVolume")[i] - self.before.column("SubnetVolume")[i]
            self.assertEqual(volume[j], traded, f"sn{netuid} volume")

    def test_alpha_the_chain_could_not_convert_an_epoch_earlier_goes_with_it(self):
        # At its epoch before this one, subnet 93's price was more than 2% under its fast moving price.
        waiting = {pair: amount for pair, amount in self.before.unconverted_gamma.items() if amount}
        self.assertEqual(waiting, {(93, 28): 359999820, (93, 53): 359999820})
        self.assertEqual(set(self.after.unconverted_gamma.values()), {0})
        simulation = Simulation(self.before, (SCENARIOS["hold"],))
        simulation.advance(1)
        self.assertEqual(simulation.unconverted_gamma()[(93, 28)], [0.0])
        sold = simulation.frame().gamma_sold[0, simulation.netuids.index(93)]
        self.assertEqual(sold, 4 * 359999820)  # two shares, two epochs

    def test_the_check_compares_them_like_any_quiet_subnet(self):
        check = verify.compare(self.before, self.after)
        self.assertTrue(check.ok, check.render())
        rows = {row.item: row for row in check.rows}
        self.assertEqual(rows["SubnetTAO"].compared, 131)  # all but subnet 49, which somebody traded on
        self.assertEqual((rows[verify.GAMMA].compared, rows[verify.GAMMA].exact), (9, 9))

    def test_a_conversion_the_chain_made_and_the_model_would_not_is_caught(self):
        wrong = copy.deepcopy(self.before)
        column = wrong.subnets["SubnetFastMovingPrice"]
        column[wrong.netuids.index(93)] = column[wrong.netuids.index(93)] * 103 // 100
        check = verify.compare(wrong, self.after)
        self.assertEqual(check.summary()["failed"], [verify.GAMMA])
        self.assertIn("sn93", check.render())


class PreviousSite(unittest.TestCase):
    """Fields that kept their meaning give the numbers the previous site gave."""

    def test_current_figures_match(self):
        now = metrics.current(snapshot(), {})
        published = legacy()
        self.assertEqual(published["block"], BLOCK)
        compared = 0
        for key, theirs in published.items():
            if not key.startswith("sn"):
                continue
            mine = now[int(key[2:])]
            for name, value in theirs.items():
                # The dereg excess is a small difference of large numbers.
                places = 1e-9 if name == "tao_dereg_excess" else 1e-12
                self.assertAlmostEqual(mine[name], value, delta=places * max(abs(value), 1e-9), msg=f"{key} {name}")
                compared += 1
        self.assertEqual(compared, 130 * 10)

    def test_subnets_the_previous_site_left_out_are_present(self):
        now = metrics.current(snapshot(), {})
        missing = sorted(set(now) - {int(key[2:]) for key in legacy() if key.startswith("sn")})
        self.assertEqual(len(missing), 2)
        for netuid in missing:
            self.assertFalse(now[netuid]["started"])

    def test_prune_order_is_by_moving_price_among_subnets_out_of_immunity(self):
        now = metrics.current(snapshot(), {})
        ranked = sorted((s["prune_rank"], s["moving_price"]) for s in now.values() if s["prune_rank"] is not None)
        self.assertEqual([rank for rank, _ in ranked], list(range(1, len(ranked) + 1)))
        prices = [price for _, price in ranked]
        self.assertEqual(prices, sorted(prices))
        for subnet in now.values():
            self.assertEqual(subnet["prune_rank"] is None, subnet["immune_blocks"] > 0)

    def test_immunity_ends_with_the_block_before_a_registration_can_remove_the_subnet(self):
        # The chain spares a subnet in every block before `registered_at + immunity`.
        snap = copy.deepcopy(snapshot())
        last, next_one = snap.netuids.index(1), snap.netuids.index(2)
        ends = snap.values["NetworkImmunityPeriod"]
        snap.subnets["NetworkRegisteredAt"][last] = snap.block + 2 - ends  # spared in the next block still
        snap.subnets["NetworkRegisteredAt"][next_one] = snap.block + 1 - ends  # can be removed in the next block
        now = metrics.current(snap, {})
        self.assertEqual((now[1]["immune_blocks"], now[1]["prune_rank"]), (1, None))
        self.assertEqual(now[2]["immune_blocks"], 0)
        self.assertIsNotNone(now[2]["prune_rank"])

    def test_emission_weights_add_up(self):
        for netuid, subnet in metrics.current(snapshot(), {}).items():
            total = sum(subnet[name] for name in ("w_burn", "w_recycle", "w_owner", "w_validator", "w_miner"))
            total += sum(fraction for _, fraction in subnet["gamma"])
            self.assertAlmostEqual(total, 1.0, places=8, msg=f"sn{netuid}")


if __name__ == "__main__":
    unittest.main()
