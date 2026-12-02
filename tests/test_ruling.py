import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from dtaostats.chain import forecast, sim
from dtaostats.chain.fixed import Q32, U64_MAX
from tests.test_closure import load_pair


def two_epochs():
    """C0049/C0053. Tempo two, no root stake, all post-H emission to validators."""
    p, _, _, _ = load_pair("golden2")
    root = sim._unpack(p["subnets"]["0"]) | {"SubnetTAO": 0}
    r = sim._unpack(p["subnets"]["93"])
    r.update(Tempo=2, LastEpochBlock=p["number"], PendingEpochAt=0, BlocksSinceLastStep=0,
             PendingOwnerCut=3, PendingServerEmission=5, PendingGammaEmission=7,
             PendingValidatorEmission=120, PendingRootAlphaDivs=11, SubnetProtocolAlpha=13, AlphaBurned=17,
             SubnetAlphaOut=10**10 + 3+5+7+120+11+13+17+539_999_846, SubnetGammaEmission=[],
             SubnetEmissionWeights=[0, 0, 0, U64_MAX, 0], RootProp=0)
    return p | {"subnets": {0:root, 93:r}}


class RulingTests(unittest.TestCase):
    def test_two_epoch_drained_alpha_and_one_base(self):
        """C0049/C0053, run_coinbase.rs:364-375,505-530. Drains at +2 and +4, final pending at +5."""
        p = two_epochs()
        r = forecast.run_scenario(p, "none", (1, 2, 4, 5), gamma_arrears={(93,28):539_999_846, (0,93):19})
        self.assertEqual(r["yield_base"][93], dict(s0_rao=str(10**10), gamma_arrear_rao="539999846",
                                                  evidence="gamma arrear captured"))
        for horizon, drained in ((1,0), (2,2*10**9+120), (4,4*10**9+120), (5,4*10**9+120)):
            self.assertEqual(r["horizons"][93][str(horizon)]["alpha_yield_pct"], 100*drained/10**10)
        self.assertEqual(r["observed"][93], {k: 100*10**9*7200*d/10**10 for k,d in
                         (("yield_per_day",1),("yield_per_week",7),("yield_per_4week",28),("yield_per_year",365.25))})

    def test_arrear_evidence_and_nonpositive_guard(self):
        """gamma.rs:242-262,311-313. A captured empty prefix and an unread prefix have different receipts."""
        p = two_epochs()
        for entries, label in ((None,"gamma arrear UNCAPTURED, 0 used"), ({},"captured: empty map")):
            row = forecast.run_scenario(p,"none",(1,),gamma_arrears=entries)["yield_base"][93]
            self.assertEqual((row["evidence"],row["s0_rao"]), (label,str(10**10+539_999_846)))
        p["subnets"][93]["SubnetAlphaOut"] = 539_999_846
        with self.assertRaisesRegex(ValueError, "SN93"):
            forecast.run_scenario(p,"none",(1,),gamma_arrears={(93,28):539_999_846})

    def test_root_proceeds_reduce_next_validator_drain(self):
        """C0053 item 1, block_step.rs:89-97, run_coinbase.rs:364-375. The first sale follows its drain."""
        p = two_epochs()
        p["subnets"][0]["SubnetTAO"] = 10**14
        p["subnets"][93].update(SubnetMovingPrice=2*Q32,PendingRootAlphaDivs=10**9)
        paths = {s:forecast.run_scenario(p,s,(2,4))["horizons"][93] for s in ("none","root")}
        self.assertEqual(paths["none"]["2"]["alpha_yield_pct"],paths["root"]["2"]["alpha_yield_pct"])
        self.assertLess(paths["root"]["4"]["alpha_yield_pct"],paths["none"]["4"]["alpha_yield_pct"])

    def test_pair3_prefix(self):
        """gamma.rs:240-262. Actual prefix adapters supply captured zero on other subnets."""
        from dtaostats.chain.capture import captured_inputs
        p,_,a,_ = load_pair("pair3")
        seed = captured_inputs(p,a)["parent"]
        rows = forecast.run_scenario(seed,"none",(1,))["yield_base"]
        self.assertEqual({n:int(v["gamma_arrear_rao"]) for n,v in rows.items() if int(v["gamma_arrear_rao"])},
                         {93:539_999_846})
        self.assertTrue(all(v["evidence"]=="gamma arrear captured" for v in rows.values()))

    def test_accounting_faults(self):
        """Worker3 x01-x05. Each injection reproduces an economic error that passes the inventory identity."""
        p = two_epochs()
        row = p["subnets"][93]
        row.update(SubnetEmissionWeights=[0,0,0,0,U64_MAX], MinerBurned=1<<31, PendingRootAlphaDivs=10**9)
        def faulty_payout(real):
            def double_burn(row, legs):
                result = real(row,legs)
                result["AlphaBurned"] += legs["burned_rao"]
                return result
            return double_burn
        def double_sell(real):
            def sell(block,row,direction,*args,**kwargs):
                fill = real(block,row,direction,*args,**kwargs)
                row["SubnetAlphaIn"] += fill[0]
                row["SubnetAlphaOut"] -= fill[0]
                return fill
            return sell
        def double_mint(real):
            def mint(*args,**kwargs):
                return real(*args,**(kwargs | {"alpha_emission_rao":2*kwargs["alpha_emission_rao"]}))
            return mint
        def double_proceeds(real):
            def sell(block,state,n,amount,root,**kwargs):
                before = state["subnets"][0]["SubnetTAO"]
                result = real(block,state,n,amount,root,**kwargs)
                if root:
                    state["subnets"][0]["SubnetTAO"] += state["subnets"][0]["SubnetTAO"] - before
                return result
            return sell
        def pay_withheld(real):
            def payout(row, explicit):
                legs, labels = real(row,explicit)
                legs["server_paid_rao"] += legs["burned_rao"]
                legs["burned_rao"] = 0
                return legs,labels
            return payout
        for probe,module,name,poison,reason in (
                ("x01",sim,"_payout",faulty_payout,"burn counter"),
                ("x02",forecast,"_fill",double_sell,"sale alpha"),
                ("x03",sim,"injection_terms",double_mint,"issuance schedule"),
                ("x04",forecast,"_sale",double_proceeds,"root reserve"),
                ("x05",sim,"_light_payout",pay_withheld,"miner withholding")):
            with self.subTest(probe=probe), patch.object(module,name,poison(getattr(module,name))):
                with self.assertRaisesRegex(ArithmeticError, reason):
                    forecast.run_scenario(p,"root_miner",(2,))

    def test_distinct_hash_seeds(self):
        """C0053 determinism. The audit hook is installed before local fixture and forecast imports."""
        script = """import tests, json
from tests.test_closure import load_pair
from dtaostats.chain.capture import captured_inputs
from dtaostats.chain.forecast import run_scenario
p,_,a,_=load_pair('golden2')
r=run_scenario(captured_inputs(p,a)['parent'],'root_miner',(72,),pot_free=a['pot_free_rao'])
print(hash('subnet-order'))
print(json.dumps(r,sort_keys=True,allow_nan=False,separators=(',',':')))
"""
        outputs = []
        for seed in ("17","613"):
            env = {k:v for k,v in os.environ.items() if not k.startswith("PYTHON")}
            env["PYTHONHASHSEED"] = seed
            data = subprocess.check_output([sys.executable,"-B","-s","-S","-c",script], env=env,
                                           cwd=Path(__file__).resolve().parents[1])
            outputs.append(data.splitlines())
        self.assertNotEqual(outputs[0][0], outputs[1][0])
        self.assertEqual(outputs[0][1], outputs[1][1])
        self.assertEqual(json.loads(outputs[0][1])["audit"]["blocks"],72)
