import json
import unittest
from fractions import Fraction
from unittest.mock import patch

from dtaostats.chain import forecast as model
from dtaostats.chain.amm import Pool, swap_fill
from dtaostats.chain.capture import captured_inputs
from dtaostats.chain.fixed import Q64
from dtaostats.chain.sim import advance_block
from tests.test_closure import PALLET, load_pair
from tools.time_forecast import golden2


class ForecastEntryTests(unittest.TestCase):
    def test_bad_arguments(self):
        """C0060 r2 §§2-3. Reject malformed requests before reading the snapshot."""
        for value in (None, (), [], [36,72], 36, "36", (True,), (1.0,), (0,), (-1,), (2,2), (36,2)):
            with self.subTest(horizons=value), self.assertRaisesRegex(ValueError, "horizons"):
                model.forecast({}, "none", value)
        with self.assertRaisesRegex(ValueError, "scenario"):
            model.forecast({}, "miner", (1,))

    def test_single_pass_nested_checkpoints(self):
        """block_step.rs:13-38, C0060 §3. Count transitions and compare every first-checkpoint row."""
        snapshot = golden2()
        original = json.dumps(snapshot)
        for s in model.SCENARIOS:
            heights = []
            def counted(parent, **kwargs):
                heights.append(parent["number"])
                return advance_block(parent, **kwargs)
            with patch.object(model,"advance_block", counted), patch("dtaostats.chain.capture.advance_block",
                        side_effect=AssertionError("second pass for escrow")):
                both = model.forecast(snapshot,s,(36,72))
            self.assertEqual(heights,list(range(snapshot["number"],snapshot["number"]+72)))
            first = model.forecast(snapshot,s,(36,))
            self.assertEqual(both["meta"],dict(sim_block=9_631_888,horizons=[36,72]))
            self.assertEqual((both["phase"],both["scenario"],both["first_flush"]),("SIMULATED",s,"captured: no recycle"))
            self.assertEqual(set(both["rows"]),set(range(1,132))-{57,109,131})
            self.assertEqual(both["labels"],first["labels"])
            for n,row in both["rows"].items():
                self.assertEqual(list(row["sim"]),[s])
                self.assertEqual(list(row["sim"][s]),["36","72"])
                self.assertEqual(row["sim"][s]["36"],first["rows"][n]["sim"][s]["36"])
                for cell in row["sim"][s].values():
                    self.assertEqual(set(cell),{"alpha_yield_pct","price_drop_pct"})
                self.assertEqual(both["labels"][n]["evidence"],"captured: empty map")
            if s=="root":
                self.assertEqual(both["totals"],{"root_sell_tao_per_block":None})
                self.assertEqual(both["checkpoint_totals"]["36"],first["checkpoint_totals"]["36"])
            else:
                self.assertNotIn("checkpoint_totals",both)
                self.assertNotIn("totals",both)
        self.assertEqual(json.dumps(snapshot),original)

    def test_sn17_two_block_cells_from_fill_and_drain(self):
        """run_coinbase.rs:41,364-375,505-530; claim_root.rs:909-911; balancer.rs:220-228."""
        snap = golden2()
        result = model.forecast(snap,"root",(1,2))
        seed = captured_inputs(snap,snap["addon"])
        state = model._opening(seed["parent"],snap["addon"]["pot_free_rao"],{})
        for offset in (1,2):
            step = advance_block(state,funding=seed["options"]["funding"],flush_recycled={},refund_dust_rao=0,
                                 no_late_writes=True,light=True,compact=True)
            state = step["next_state"]
            self.assertEqual(list(step["payouts"]),[] if offset==1 else [17])
        r = snap["subnets"]["17"]
        pool = state["subnets"][17]
        pending = ("PendingOwnerCut","PendingServerEmission","PendingGammaEmission","PendingRootAlphaDivs",
                   "PendingValidatorEmission")
        base = r[PALLET+"SubnetAlphaOut"] - r[PALLET+"SubnetProtocolAlpha"] - r["AlphaAssets.AlphaBurned"]
        base -= sum(r[PALLET+k] for k in pending)
        accrued = step["pre"][17]["PendingValidatorEmission"]
        sale = swap_fill(snap["number"]+1,Pool(pool["SubnetTAO"],pool["SubnetAlphaIn"],pool["SwapBalancer"]),
                         "sell",step["pre"][17]["PendingRootAlphaDivs"],1000,mechanism=1,
                         initialized=True,fee_rate=pool["FeeRate"],drop_fees=True)
        paid, received = int(sale["paid_in_rao"]), int(sale["paid_out_rao"])
        def price(tao, alpha, quote):
            return (((10**18-quote)*Q64//quote) * (tao*Q64//alpha)) >> 64
        start = price(r[PALLET+"SubnetTAO"],r[PALLET+"SubnetAlphaIn"],r["Swap.SwapBalancer"]["quote"])
        end = price(pool["SubnetTAO"]-received,pool["SubnetAlphaIn"]+paid,sale["quote_parts"])
        self.assertEqual(received,111_488_467)
        self.assertEqual(result["rows"][17]["sim"]["root"]["2"],dict(
            alpha_yield_pct=float(Fraction(100*accrued,base)), price_drop_pct=float(Fraction(100*(start-end),start))))
        self.assertEqual(result["checkpoint_totals"],{"1":{"root_sell_tao_per_block":0},
                         "2":{"root_sell_tao_per_block":float(Fraction(received,2*10**9))}})

    def test_root_total_includes_unlisted_and_resets_parent(self):
        """run_coinbase.rs:41,458-530; claim_root.rs:909-911. Controlled drain on an unlisted origin."""
        snap = golden2()
        r = snap["subnets"]["57"]
        r[PALLET+"PendingEpochAt"] = snap["number"]+1
        r[PALLET+"SubnetAlphaOut"] = r[PALLET+"PendingRootAlphaDivs"] = 10**9
        snap["subnets"]["0"][PALLET+"SubnetRootSellTao"] = 17
        r[PALLET+"SubnetRootSellTao"] = 123
        pool = Pool(r[PALLET+"SubnetTAO"],r[PALLET+"SubnetAlphaIn"],r["Swap.SwapBalancer"]["quote"])
        quote = swap_fill(snap["number"],pool,"sell",10**9,1000,mechanism=1,
                          fee_rate=r["Swap.FeeRate"],initialized=True,drop_fees=True)
        expected = int(quote["paid_out_rao"])
        self.assertEqual(expected,4_613_711)
        result = model.forecast(snap,"root",(1,))
        self.assertNotIn(57,result["rows"])
        self.assertEqual(result["checkpoint_totals"]["1"],{"root_sell_tao_per_block":expected/10**9})
        self.assertEqual(json.dumps(result),json.dumps(model.forecast(snap,"root",(1,))))

    def test_capture_link_and_undefined_rows(self):
        """gamma.rs:242-262, C0049:7-22, C0055 spot. A missing denominator only invalidates dependent metrics."""
        snap = golden2()
        for edits in ({"hash":"wrong"}, {"block":0}, {"fake":True}, {"error":"truncated"}, {"count":1},
                      {"alpha_rao_total":1}, {"alpha_rao_by_source":{"93":1}}):
            with self.subTest(edits=edits), self.assertRaisesRegex(ValueError,"UGE"):
                model.forecast(snap | {"uge":snap["uge"] | edits},"none",(1,))
        r = snap["subnets"]["17"]
        r[PALLET+"SubnetProtocolAlpha"] = r[PALLET+"SubnetAlphaOut"]
        snap["subnets"]["18"][PALLET+"SubnetTAO"] = 0
        r = model.forecast(snap | {"uge":None,"escrow":None},"none",(1,))
        for n,bad,good,reason in ((17,"alpha_yield_pct","price_drop_pct","S0 <= 0"),
                                  (18,"price_drop_pct","alpha_yield_pct","opening spot <= 0")):
            cell = r["rows"][n]["sim"]["none"]["1"]
            self.assertIsNone(cell[bad])
            self.assertIsInstance(cell[good],float)
            self.assertEqual(r["labels"][n]["undefined"],[reason])
            self.assertEqual(r["labels"][n]["evidence"],"gamma arrear UNCAPTURED, 0 used")
        p,_,a,_ = load_pair("pair3")
        r = model.forecast(p | {"addon":a},"none",(1,))
        self.assertEqual(r["labels"][93]["gamma_arrear_rao"],"539999846")
        self.assertEqual(r["labels"][93]["evidence"],"gamma arrear captured")

    def test_terminal_fields_at_configured_horizon(self):
        """C0031:2-6, C0060 §§3-4. Exercise the public 201600 and 7200 wiring on a reduced network."""
        snap = golden2()
        # A registered, non-emitting, tempo-zero row leaves price constant. Its observed validator rate is nonzero.
        n = 17
        row = snap["subnets"][str(n)] | {PALLET+"NetworkRegistrationAllowed":False, PALLET+"Tempo":0}
        parent = {k:v for k,v in snap.items() if k not in ("addon","escrow","uge")}
        parent["subnets"] = {"0":snap["subnets"]["0"],str(n):row}
        for s,k in (("root","net_yield_pct"),("root_miner","est_yield_pct")):
            result = model.forecast(parent,s,(2,7200,201600))
            cells = result["rows"][n]["sim"][s]
            for h in ("2","7200"):
                self.assertEqual(set(cells[h]),{"alpha_yield_pct","price_drop_pct"})
            fpy = result["rows"][n]["observed"]["yield_per_4week"]
            self.assertGreater(fpy,0)
            self.assertEqual(cells["201600"],dict(alpha_yield_pct=0.0,price_drop_pct=0.0) | {k:fpy})
            if s=="root":
                self.assertEqual(result["totals"],result["checkpoint_totals"]["7200"])
                self.assertEqual(result["totals"]["root_sell_tao_per_block"],0)
