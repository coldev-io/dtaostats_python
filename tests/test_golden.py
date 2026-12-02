import copy
import json
import unittest
from pathlib import Path

from dtaostats.chain.fixed import U64_MAX
from dtaostats.chain.phases import DRAIN, END, OBSERVED, PRE, STEP
from dtaostats.chain.sim import GOLDEN_ROWS, PENDINGS, advance_block


PAIR = Path(__file__).parent / "fixtures" / "p2-golden1-pair-9632036-decoded.json"
PREFIX = "SubtensorModule."
STRICT_MATCHES = {
    "SubnetTaoInEmission": 30, "SubnetExcessTao": 84, "SubnetAlphaInEmission": 132,
    "SubnetAlphaOutEmission": 132, "SubnetProtocolAlpha": 84, "PendingServerEmission": 132,
    "PendingValidatorEmission": 132, "PendingRootAlphaDivs": 132, "PendingOwnerCut": 132,
    "PendingGammaEmission": 132, "SubnetMovingPrice": 130, "RootProp": 4,
}


def bits(v):
    return v["bits"] if isinstance(v, dict) and "bits" in v else v


class GoldenBlockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pair = json.loads(PAIR.read_bytes())
        cls.parent = pair["blocks"]["9632036"]
        cls.child = pair["blocks"]["9632037"]
        cls.spec = pair["spec_version"]
        cls.members = pair["netuids"]
        cls.strict = advance_block(cls.parent)
        cls.funding = {n: dict(initialized=True, buy_resolves=True, injection_resolves=True,
                               refund_succeeds=True) for n in cls.members}
        cls.conditional = advance_block(cls.parent, funding=cls.funding, flush_recycled={}, no_late_writes=True)

    def test_pair_identity_generation_and_quiet_schedule(self):
        """ps/coinbase/run_coinbase.rs:417-432,458-548; ps/coinbase/subnet_emissions.rs:427-455; golden-fields-p2 group 1."""
        self.assertEqual(self.spec, 497)
        self.assertEqual(self.child["parentHash"], self.parent["hash"])
        self.assertEqual(self.child["number"], self.parent["number"] + 1)
        self.assertEqual(len(self.members), 132)
        for state in (self.parent, self.child):
            self.assertEqual(set(map(int, state["subnets"])), set(self.members))
            for n in self.members:
                self.assertEqual(self.strict["meta"]["generation"][n], state["subnets"][str(n)][PREFIX + "NetworkRegisteredAt"])
        self.assertEqual(self.strict["epoch"]["statuses"], {n: "not due" if n else "outside schedule" for n in self.members})
        for n in self.members:
            for name in ("LastEpochBlock", "SubnetEpochIndex", "PendingEpochAt", "BlocksSinceLastStep"):
                self.assertEqual(self.strict[DRAIN]["subnets"][n][name], self.child["subnets"][str(n)][PREFIX + name], (n, name))
        observed = self.strict[OBSERVED]
        self.assertEqual(observed["hash"], self.parent["hash"])
        for phase in (OBSERVED, PRE, DRAIN, STEP, END):
            self.assertEqual(self.strict[phase]["phase"], phase)
            self.assertEqual(self.strict[phase]["block"], self.parent["number"] + int(phase != OBSERVED))
        self.assertEqual(observed["globals"]["EmissionGateBar"], self.strict[PRE]["globals"]["EmissionGateBar"])

    def test_all_thirteen_counters(self):
        """ps/coinbase/run_coinbase.rs:101-222,313-405; block_step.rs:21-31; golden-fields-p2 group 3."""
        self.assertEqual(set(GOLDEN_ROWS), set(STRICT_MATCHES))
        for name in GOLDEN_ROWS:
            phase = STEP if name in ("SubnetMovingPrice", "RootProp") else PRE
            for mode, result, target in (("captured", self.strict, STRICT_MATCHES[name]),
                                         ("conditional", self.conditional, 132)):
                with self.subTest(counter=name, mode=mode):
                    matches = 0
                    for n in self.members:
                        cell = result[phase]["subnets"][n][name]
                        if isinstance(cell, dict):
                            self.assertTrue(cell["missing"], (phase, n, name))
                            continue
                        expected = bits(self.child["subnets"][str(n)][PREFIX + name])
                        self.assertEqual(int(cell), expected, (phase, n, name, cell, expected))
                        matches += 1
                    self.assertEqual(matches, target)
        for result in (self.strict, self.conditional):
            self.assertEqual(result[PRE]["globals"]["EmissionGateBar"],
                             bits(self.child["globals"][PREFIX + "EmissionGateBar"]))

    def test_sn72_double_root_floor(self):
        """ps/coinbase/run_coinbase.rs:344-405. Four independently observed deltas, including one rao of split dust."""
        r = self.strict[PRE]["subnets"][72]
        prior = self.strict[OBSERVED]["subnets"][72]
        deltas = {k: int(r[k]) - int(prior[k]) for k in PENDINGS}
        self.assertEqual(deltas, dict(PendingOwnerCut=199_999_999, PendingServerEmission=330_009_999,
                                      PendingValidatorEmission=410_516_398, PendingRootAlphaDivs=59_473_600))
        self.assertEqual(469_989_999 - deltas["PendingValidatorEmission"] - deltas["PendingRootAlphaDivs"], 1)
        self.assertEqual((r["SubnetTaoInEmission"], r["SubnetAlphaOutEmission"]), ("0", "1000000000"))

    def test_conditional_pool_supplies_and_weights(self):
        """ps/staking/stake_utils.rs:1011-1036, ps/coinbase/run_coinbase.rs:193-222. Independent closing stock checks."""
        for n in self.members:
            row = self.conditional[STEP]["subnets"][n]
            child = self.child["subnets"][str(n)]
            for pallet, fields in (
                ("SubtensorModule.", ("SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "SubnetGammaPrice",
                                      "SubnetFastMovingPrice", "SubnetOwnerCutAccrued")),
                ("AlphaAssets.", ("TotalAlphaIssuance", "AlphaBurned", "AlphaRecycled")),
                ("Swap.", ("BalancerAlphaReservoir", "BalancerTaoReservoir")),
            ):
                for k in fields:
                    value = row[k]
                    self.assertEqual(int(value) if value is not None else None, bits(child[pallet + k]), (n, k))
            self.assertEqual(row["SwapBalancer"], child["Swap.SwapBalancer"]["quote"])
        for k, key in (("TotalStake", PREFIX + "TotalStake"), ("TotalIssuance", PREFIX + "TotalIssuance"),
                       ("Balances.TotalIssuance", "Balances.TotalIssuance")):
            self.assertEqual(int(self.conditional[STEP]["globals"][k]), self.child["globals"][key])

    def test_missing_effects_and_optional_continuation(self):
        """ps/coinbase/block_step.rs:21-39, staking/basket_flush.rs:782-815. Next-state consumes integers only."""
        self.assertIn("missing", self.strict[STEP]["subnets"][1]["RootProp"])
        self.assertIn("missing", self.strict[END]["subnets"][72]["PendingServerEmission"])
        self.assertIn("missing", self.conditional[END]["globals"]["Timestamp.Now"])
        with self.assertRaisesRegex(ValueError, "cannot seed another step"):
            advance_block(self.strict["next_state"])
        state = self.conditional["next_state"]
        later = advance_block(state, funding=self.funding, flush_recycled={}, no_late_writes=True)
        self.assertEqual(later[OBSERVED]["provenance"], "simulated parent")
        for n in self.members:
            self.assertEqual(later[OBSERVED]["subnets"][n]["SubnetMovingPrice"],
                             self.conditional[STEP]["subnets"][n]["SubnetMovingPrice"])
        self.assertEqual(later[PRE]["block"], self.child["number"] + 1)

    def test_all_disabled_recycles_entire_credit(self):
        """ps/tests/coinbase.rs:214-259; ps/coinbase/run_coinbase.rs:225-230,313-322."""
        parent = copy.deepcopy(self.parent)
        for r in parent["subnets"].values():
            r[PREFIX + "SubnetEmissionEnabled"] = False
        out = advance_block(parent, flush_recycled={})
        self.assertEqual(out["recycled_credit_rao"]["value"], "500000000")
        for k in ("TotalIssuance", "Balances.TotalIssuance"):
            self.assertEqual(out[PRE]["globals"][k], out[OBSERVED]["globals"][k])
        r = out[PRE]["subnets"][72]
        self.assertEqual((r["SubnetExcessTao"], r["SubnetTaoInEmission"], r["SubnetAlphaOutEmission"]),
                         ("0", "0", "1000000000"))

    def test_refund_dust_requires_a_currency_outcome(self):
        """ps/coinbase/tao.rs:283-315, ps/lib.rs:268-280. A refunded spend can reap pot dust."""
        parent = copy.deepcopy(self.parent)
        row = parent["subnets"]["3"]
        row[PREFIX + "SubnetTAO"] = 100
        row[PREFIX + "SubnetAlphaIn"] = 999_999
        strict = advance_block(parent, funding=self.funding)
        self.assertIsNotNone(strict[PRE]["fills"][3]["error"])
        zero = advance_block(parent, funding=self.funding, refund_dust_rao=0)
        seven = advance_block(parent, funding=self.funding, refund_dust_rao=7)
        for k in ("TotalIssuance", "Balances.TotalIssuance"):
            self.assertIn("missing", strict[PRE]["globals"][k])
            self.assertEqual(int(zero[PRE]["globals"][k]) - int(seven[PRE]["globals"][k]), 7)

    def test_gamma_pass_through_on_due_epoch(self):
        """ps/coinbase/run_coinbase.rs:382-391,553-578; ps/subnets/gamma.rs:240-271,280-314."""
        parent = copy.deepcopy(self.parent)
        sn = parent["subnets"]["72"]
        sn[PREFIX + "PendingEpochAt"] = parent["number"] + 1
        sn[PREFIX + "SubnetEpochConsensus"] = "Yuma"
        sn[PREFIX + "UnconvertedGammaEmission"] = {1: 12345}
        share = U64_MAX // 10
        sn[PREFIX + "SubnetGammaEmission"] = [[1, share]]
        sn[PREFIX + "SubnetEmissionWeights"][4] -= share
        parent["subnets"]["1"][PREFIX + "SubnetGammaEnabled"] = True
        receipt = advance_block(parent, funding=self.funding, keys={72: {}}, flush_recycled={}, legacy_gamma=True)
        pre = receipt[PRE]["subnets"][72]
        carried = receipt["gamma_pass_through"]["subnets"][72]
        self.assertGreater(int(pre["PendingGammaEmission"]), sn[PREFIX + "PendingGammaEmission"])
        self.assertEqual((carried["PendingGammaEmission"], carried["UnconvertedGammaEmission"]),
                         (pre["PendingGammaEmission"], {1: "12345"}))
        self.assertEqual(receipt["epoch"]["drained_rao"][72], {k: pre[k] for k in PENDINGS})
        self.assertEqual([receipt[DRAIN]["subnets"][72][k] for k in PENDINGS], ["0"] * 4)
        self.assertIn("missing", receipt[STEP]["subnets"][72]["PendingGammaEmission"])
        self.assertIn("missing", receipt[STEP]["subnets"][1]["SubnetMovingPrice"])
        self.assertIn("missing", receipt[STEP]["subnets"][72]["MinerBurned"])
        explicit = dict(burned_rao=0, recycled_rao=0, withheld_miner_rao=0, total_incentive_rao=0)
        scenario = advance_block(parent, funding=self.funding, keys={72: {}}, epoch_outcomes={72: explicit},
                                 flush_recycled={}, no_late_writes=True, legacy_gamma=True)
        self.assertIn("missing", scenario[END]["subnets"][1]["SubnetMovingPrice"])
        state = scenario["next_state"]
        self.assertEqual(state["label"], "SIMULATED")
        self.assertEqual((state["subnets"][72]["PendingGammaEmission"], state["subnets"][72]["UnconvertedGammaEmission"]),
                         (int(carried["PendingGammaEmission"]), {1: 12345}))
        later = advance_block(state, funding=self.funding, flush_recycled={})
        self.assertEqual(later[OBSERVED]["subnets"][72]["PendingGammaEmission"], carried["PendingGammaEmission"])
