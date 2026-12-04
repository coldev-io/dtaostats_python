import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from dtaostats.chain.amm import PERQUINTILL, Pool, _swap_output, liquidity_trial, spot, swap_fill
from dtaostats.chain.capture import _archive_arrears, _escrow_quotes, captured_inputs
from dtaostats.chain.emission import Subnet, demand_shares
from dtaostats.chain.fixed import Q32, Q64
from dtaostats.chain.phases import DRAIN, END, OBSERVED, PRE, STEP
from dtaostats.chain.sim import GOLDEN_ROWS, PENDINGS, advance_block


FIX = Path(__file__).parent / "fixtures"
PALLET = "SubtensorModule."


def load_pair(tag):
    pair = json.loads(next(FIX.glob(f"p2-{tag}*decoded.json")).read_bytes())
    addon = json.loads((FIX / f"p2-{tag}-addon-summary.json").read_bytes())["blocks"]
    a, b = sorted(pair["blocks"], key=int)
    if tag == "golden2":
        uge = json.loads((FIX / "p2-golden2-uge-9631888-summary.json").read_bytes())
        lots = _archive_arrears(pair["blocks"][a], uge)
        addon[a]["unconverted_gamma_emission"] = {"entries": [[s,t,v] for (s,t),v in lots.items()]}
    return pair["blocks"][a], pair["blocks"][b], addon[a], addon[b]


class ReviewVectors(unittest.TestCase):
    def test_s1_short_credit_in_storage_order(self):
        """ps/subnets/subnet.rs:56-60, ps/lib.rs:2724-2726, cb/run_coinbase.rs:101-119,171-189,228-230."""
        p, _, addon, _ = load_pair("golden2")
        seed = captured_inputs(p, addon)
        parent = seed["parent"] | {"subnets": {str(n): p["subnets"]["0" if not n else "1"] for n in (0, 1, 256)}}
        funding = {n: seed["options"]["funding"][1] for n in (1, 256)}
        # Native inject accepts maps and a credit independently. Exercise that boundary through the block driver.
        terms = dict(tao_in_q32=400_000_000 * Q32, alpha_in_q32=0, excess_tao_q32=0, alpha_out_q32=0)
        with patch("dtaostats.chain.sim.injection_terms", return_value=terms):
            step = advance_block(parent, funding=funding)
        self.assertEqual(step[PRE]["block_credit_rao"], "500000000")
        self.assertEqual([step[PRE]["subnets"][n]["SubnetTaoInEmission"] for n in (256, 1)], ["400000000", "0"])
        self.assertEqual(step["recycled_credit_rao"]["value"], "100000000")

    def test_u1_whole_vs_raw_wrap(self):
        """cb/run_coinbase.rs:581-590. Two representable I96F32 opening EMAs straddle 2^64 whole."""
        half = (1 << 63) * Q32
        for offset, expected in ((-1, True), (0, False), (Q32, False), (Q32 + 1, True)):
            rows = {n: Subnet(True, 1, True, True, True, 1, ema, 0) for n, ema in ((1, half), (2, half + offset))}
            shares, root_allowed = demand_shares(rows)
            self.assertEqual(root_allowed, expected)
            self.assertTrue(all(v > 0 for v in shares.values()))
        # 2^32 whole = 2^96 raw: a 96-bit mask incorrectly wraps here.
        self.assertTrue(demand_shares({1: Subnet(True, 1, True, True, True, 1, 1 << 64, 0)})[1])

    def test_a1_saturating_complement(self):
        """sw/balancer.rs:115-117,220-228,275-295. Include an out-of-range decoded quote."""
        for q, expected in ((PERQUINTILL - 1, 1), (PERQUINTILL, 0), (PERQUINTILL + 1, 0)):
            p = Pool(5, 1, q)
            self.assertEqual(p.base_parts, expected)
            self.assertEqual(spot(1, p), (expected * Q64 // q) * 5)
        self.assertIsNone(liquidity_trial(Pool(10**12, 10**12, PERQUINTILL + 1), 0, 0))
        self.assertEqual(liquidity_trial(Pool(PERQUINTILL, 0, PERQUINTILL+1), 0, 2), PERQUINTILL//2)
        for q in (PERQUINTILL-1, PERQUINTILL, PERQUINTILL+1):
            pool = Pool((1 << 64)-1, 10**6, q)
            for direction, limit in (("buy", 10**15), ("sell", 1000)):
                with patch("dtaostats.chain.amm._swap_output", wraps=_swap_output) as output:
                    fill = swap_fill(0, pool, direction, 1, limit, mechanism=1, fee_rate=0,
                                     initialized=True, drop_fees=True)
                if direction == "sell" and q >= PERQUINTILL:
                    self.assertEqual(fill["error"], "PriceLimitExceeded")
                else:
                    weights = (q, max(0, PERQUINTILL-q))
                    self.assertEqual(output.call_args_list[0].args[-2:], weights if direction=="buy" else weights[::-1])


class CaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pairs = {}
        for tag in ("golden2", "pair3"):
            p, child, a, audit = load_pair(tag)
            if tag == "golden2":
                evidence = dict(escrow=json.loads((FIX/"p2-golden2-escrow-9631888-summary.json").read_bytes()))
            else:
                queue = json.loads((FIX/"p2-pair3-basket-9632520-summary.json").read_bytes())
                evidence = dict(child_queue=(child, queue))
            seed = captured_inputs(p, a, **evidence)
            step = advance_block(seed["parent"], **seed["options"])
            cls.pairs[tag] = p, child, a, audit, seed, step

    def compare(self, step, child, key, phase, unresolved=()):
        self.assertEqual(set(step[phase]["subnets"]), set(map(int, child["subnets"])))
        self.assertEqual(len(child["subnets"]), 132)
        for n, row in step[phase]["subnets"].items():
            with self.subTest(block=child["number"], counter=key, netuid=n, phase=phase):
                if n in unresolved:
                    self.assertTrue(row[key]["missing"])
                    continue
                y = child["subnets"][str(n)][PALLET + key]
                self.assertEqual(int(row[key]), y["bits"] if isinstance(y, dict) else y)

    def test_independent_capture_guards(self):
        """cb/tao.rs:265-315; staking/basket_flush.rs:274-355,486-517. One corrupted predicate per vector."""
        p, _, a, _, _, _ = self.pairs["golden2"]
        high = (1 << 64)-1
        # c02-c07, c16. Keep the two leg counts consistent when forging a classification.
        bad = dict(recycle=1, recycle_alpha_rao=1, threshold_rao=500001, not_exist=1, selected_hotkey_on_root=False,
                   after_cursor=58, deferred=56, seed_migration_present=True, batch=54, rows=56, dust=3)
        for key in (*bad, "relabel"):
            altered = copy.deepcopy(a)
            f = altered["flush_for_next_block"]
            if key == "relabel":
                row = next(r for r in f["rows_by_netuid"] if r[2]=="batch")
                row[2]="dust"
                f["batch"]-=1
                f["dust"]+=1
            else:
                f[key]=bad[key]
            with self.subTest(key=key):
                result=captured_inputs(p,altered)
                self.assertIn("missing",result["on_shared_failure"])
                self.assertIsNone(result["options"]["flush_recycled"])
        # c08-c13, c15. Poison the same pot in isolation in every case.
        for key in ("floor","headroom","unread","pot_absent","pot_frozen_or_reserved_nonzero","dissolve_cleanup_queue",
                    "Freezes","Holds","Locks","Reserves","references","consumers","inactive"):
            altered = copy.deepcopy(a)
            pp=p
            if key in ("floor","headroom","unread"):
                altered["pot_free_rao"]["72"]={"floor":499,"headroom":high,"unread":None}[key]
            elif key in altered["balances_nonempty"]:
                altered["balances_nonempty"][key].append(72)
            elif key in ("references","consumers"):
                altered["pot_providers_consumers"]["72"]=[2,0] if key=="references" else [1,1]
            elif key=="inactive":
                pp=p | {"subnets":p["subnets"] | {"72":p["subnets"]["72"] | {PALLET+"NetworksAdded":False}}}
            else:
                altered[key].append(72)
            with self.subTest(key=key):
                opts=captured_inputs(pp,altered)["options"]
                self.assertFalse({"buy_resolves","injection_resolves","refund_succeeds"} & opts["funding"][72].keys())
                self.assertIsNone(opts["refund_dust_rao"])
        altered=copy.deepcopy(a)
        altered["PalSwapInitialized_false"].append(72)
        self.assertNotIn("initialized",captured_inputs(p,altered)["options"]["funding"][72])
        with self.assertRaises(ValueError):
            captured_inputs(p,a | {"hash":"wrong"})

    def test_terminal_quotes_and_observed_requeue(self):
        """staking/basket_views.rs:31-75; staking/basket_flush.rs:527-553,779-815."""
        p, _, a, _, seed, _ = self.pairs["golden2"]
        self.assertIsNone(captured_inputs(p,a)["options"]["flush_recycled"])
        quotes = seed["escrow_quotes"]
        self.assertEqual(len(quotes),55)
        self.assertEqual(tuple(map(min, zip(*quotes.values(), strict=True))), (1_130_377_355,1_308_656_091))
        self.assertTrue(all(len(q)==2 for q in quotes.values()))
        escrow=json.loads((FIX/"p2-golden2-escrow-9631888-summary.json").read_bytes())
        escrow["per_origin"]["1"]["held_after"]=0
        self.assertIsNone(captured_inputs(p,a,escrow=escrow)["options"]["flush_recycled"])
        p,child,a,_,seed,_=self.pairs["pair3"]
        q=json.loads((FIX/"p2-pair3-basket-9632520-summary.json").read_bytes())
        self.assertEqual(len(q["child_rows_by_netuid"]),89)
        self.assertIn("observed child queue",seed["flush_evidence"])
        q["child_rows_by_netuid"]["1"]+=1
        self.assertIsNone(captured_inputs(p,a,child_queue=(child,q))["options"]["flush_recycled"])

    def test_escrow_evidence_predicates(self):
        """basket_views.rs:31-75, basket_flush.rs:773-815. Isolate e01-e15 on one accepted batch origin."""
        p,_,a,_,seed,step = self.pairs["golden2"]
        escrow = json.loads((FIX/"p2-golden2-escrow-9631888-summary.json").read_bytes())
        h = escrow["per_origin"]["1"]
        selected = [(1,h["credit"],"batch")]
        def verify(e):
            return _escrow_quotes(seed["parent"],seed["options"],selected,e)
        with patch("dtaostats.chain.capture.advance_block",return_value=step):
            for key in ("hash","block"):
                with self.subTest(id="e01",key=key), self.assertRaises(ValueError):
                    verify(escrow | {key:"wrong"})
            for key in ("fake","error"):
                with self.subTest(id="e02",key=key):
                    self.assertIsNone(verify(escrow | {key:True}))
            for probe,changes in (
                    ("e04",{"held_after":h["held_after"]+1}),
                    ("e05",{"assigned":h["assigned"]+1,"held_after":h["held_after"]+1}),
                    ("e06",{"credit":h["credit"]+1}), ("e07",{"row_epoch":h["pool_epoch"]+1}),
                    ("e07",{"share_present":False}), ("e08",{"retired":True}), ("e08",{"denominator_zero":True}),
                    ("e09",{"class":"dust"})):
                with self.subTest(id=probe,changes=changes):
                    self.assertIsNone(verify(escrow | {"per_origin":{"1":h | changes}}))
            r = step[DRAIN]["subnets"][1]
            pool = Pool(int(r["SubnetTAO"]), int(r["SubnetAlphaIn"]), r["SwapBalancer"])
            with patch("dtaostats.chain.capture.swap_fill",wraps=swap_fill) as fills:
                self.assertEqual(verify(escrow), {1:seed["escrow_quotes"][1]})
                self.assertEqual([c.args[3] for c in fills.call_args_list],[h["held"],h["held_after"]])
                for c in fills.call_args_list:
                    self.assertTrue(c.kwargs["drop_fees"])  # e12
                    self.assertEqual(c.args[1],pool)  # e13
            for alpha in (h["held"],h["held_after"]):
                def zero_quote(block,pool,side,amount,*args,**kwargs):
                    return {"error":None, "paid_out_rao":"0" if amount==alpha else "1"}
                with self.subTest(id="e10/e11/e15",alpha=alpha), patch("dtaostats.chain.capture.swap_fill",zero_quote):
                    self.assertIsNone(verify(escrow))
            for held in (0,pool.alpha*1000):
                bad = h | {"held":held, "held_after":held+h["assigned"]}
                with self.subTest(id="e14",held=held), patch("dtaostats.chain.capture.swap_fill",
                        return_value={"error":None,"paid_out_rao":"1"}):
                    self.assertIsNone(verify(escrow | {"per_origin":{"1":bad}}))
        due = step | {"epoch":{"statuses":{1:"drained"}}}
        with patch("dtaostats.chain.capture.advance_block",return_value=due):
            self.assertIsNone(verify(escrow))  # e03

    def test_child_queue_evidence_predicates(self):
        """basket_flush.rs:527-553. e16-e18 require a linked, complete, successful capture."""
        p,child,a,_,_,_ = self.pairs["pair3"]
        q = json.loads((FIX/"p2-pair3-basket-9632520-summary.json").read_bytes())
        for dc,dq in (({"parentHash":"wrong"},{}), ({},{"hash":"wrong"}), ({},{"parent_block":0}),
                      ({},{"block":0}), ({"number":0},{"block":0})):
            with self.subTest(child=dc,queue=dq), self.assertRaises(ValueError):
                captured_inputs(p,a,child_queue=(child | dc,q | dq))
        for bad in ({"child_rows_by_netuid":{}},{"fake":True},{"error":True}):
            with self.subTest(bad=bad):
                self.assertIsNone(captured_inputs(p,a,child_queue=(child,q | bad))["options"]["flush_recycled"])

    def test_pair3_strict_parent_and_explicit_outcomes(self):
        """cb/run_coinbase.rs:505-530,817-892, cb/block_step.rs:70-97. Closing deltas are explicit outcomes."""
        p,child,a,_,seed,_=self.pairs["pair3"]
        strict=captured_inputs(p,a)
        step=advance_block(strict["parent"],**strict["options"])
        self.compare(step,child,"RootProp",STEP,set(step[STEP]["subnets"])-{0,57,109,131})
        facts=json.loads((FIX/"p2-pair3-sn107-epoch-facts.json").read_bytes())
        self.assertEqual((facts["parent"]["hash"],facts["child"]["hash"]),(p["hash"],child["hash"]))
        sn=facts["sn107"]
        legs={k+"_rao":sn["child"][field]-sn["parent"][field] for k,field in
              (("burned","AlphaAssets.AlphaBurned"),("recycled","AlphaAssets.AlphaRecycled"))}
        self.assertEqual(legs,{"burned_rao":0,"recycled_rao":0})
        for field in ("AlphaBurned", "AlphaRecycled"):
            self.assertEqual(int(step[PRE]["subnets"][107][field]), sn["parent"]["AlphaAssets."+field])
        events = facts["child_events"]["sn107_first_attribute_or_netuid_field"]
        event, = [e for e in events if e["event"] == PALLET+"IncentiveAlphaEmittedToMiners"]
        self.assertEqual(sum(event["attributes"]["emissions"]), 132_839_615_190)
        step=advance_block(seed["parent"],**seed["options"],light=True,epoch_outcomes={107:legs},
                           consistency_witness={107:True})
        light=advance_block(seed["parent"],**seed["options"],light=True,consistency_witness={107:True})
        self.assertEqual(light["next_state"],step["next_state"])
        self.assertEqual(light["epoch"]["leg_labels"][107]["burned_rao"],"SIMULATED light aggregate")
        for field in ("SubnetAlphaOut","TotalAlphaIssuance","AlphaBurned","AlphaRecycled","RootProp"):
            prefix="AlphaAssets." if field in ("TotalAlphaIssuance","AlphaBurned","AlphaRecycled") else PALLET
            x=sn["child"][prefix+field]
            self.assertEqual(int(step[STEP]["subnets"][107][field]),x["bits"] if isinstance(x,dict) else x)
        self.assertEqual(step["epoch"]["leg_labels"][107]["burned_rao"],"EXPLICIT")

    def test_captured_golden2_closure_and_late_sells(self):
        """cb/run_coinbase.rs:101-230,313-405; cb/block_step.rs:21-32. No child data in seed."""
        p, b, _, audit, _, step = self.pairs["golden2"]
        self.assertEqual(p["hash"], b["parentHash"])
        self.assertFalse(any(s == "drained" for s in step["epoch"]["statuses"].values()))
        for key in GOLDEN_ROWS:
            self.compare(step, b, key, STEP if key in ("SubnetMovingPrice", "RootProp") else PRE)
            if key in PENDINGS:
                self.compare(step, b, key, DRAIN)
        self.assertEqual(step[PRE]["globals"]["EmissionGateBar"], b["globals"][PALLET+"EmissionGateBar"]["bits"])
        for n in (24, 48):
            self.assertLess(b["subnets"][str(n)][PALLET+"SubnetTAO"], int(step[STEP]["subnets"][n]["SubnetTAO"]))
            self.assertIn("missing", step[END]["subnets"][n]["SubnetTAO"])
        self.assertEqual(audit["events"]["count"], 242)

    def test_parent_evidence_provenance(self):
        """cb/tao.rs:265-315; staking/basket_flush.rs:286-333,504-553. Wrong hashes or restrictions cannot certify."""
        for tag, sizes in (("golden2", (55, 2)), ("pair3", (70, 19))):
            p, b, a, audit, seed, _ = self.pairs[tag]
            self.assertEqual((seed["batch"], seed["dust"]), sizes)
            retry = seed["on_shared_failure"]
            self.assertEqual((len(retry["requeue"]), len(retry["retain"])), sizes)
            self.assertEqual(retry["recycled_rao"], "0")
            self.assertFalse(retry["requeue"].keys() & retry["retain"].keys())
            self.assertEqual(seed["options"]["flush_recycled"], {})
            self.assertEqual(sum(r["initialized"] for r in seed["options"]["funding"].values()), 131)
            self.assertEqual({int(n) for n, r in seed["parent"]["subnets"].items() if not r["Swap.PalSwapInitialized"]}, {0})
            self.assertTrue(all(r["buy_resolves"] and r["injection_resolves"] for r in seed["options"]["funding"].values()))
            with self.assertRaises(ValueError):
                captured_inputs(p, audit)
            altered = copy.deepcopy(a)
            altered["pot_free_rao"]["72"] = 499
            altered["balances_nonempty"]["Holds"].append(1)
            altered["flush_for_next_block"]["deferred"] = 0
            opts = captured_inputs(p, altered)["options"]
            self.assertIsNone(opts["flush_recycled"])
            self.assertNotIn("refund_succeeds", opts["funding"][72])
            self.assertNotIn("buy_resolves", opts["funding"][1])
            self.assertEqual(b["parentHash"], p["hash"])

    def test_pair3_parent_only_gate_schedule_gamma(self):
        """cb/subnet_emissions.rs:427-455; cb/run_coinbase.rs:458-548,553-578; subnets/gamma.rs:264-271."""
        p, b, addon, audit, _, queue_step = self.pairs["pair3"]
        parent_only = captured_inputs(p, addon)
        step = advance_block(parent_only["parent"], **parent_only["options"])
        self.assertEqual((step[OBSERVED]["globals"]["EmissionGateBar"], step[PRE]["globals"]["EmissionGateBar"]),
                         (87_712_833_055_429_284, 87_618_106_893_674_728))
        self.assertEqual(step[PRE]["globals"]["EmissionGateBar"], b["globals"][PALLET+"EmissionGateBar"]["bits"])
        for key in GOLDEN_ROWS:
            phase = STEP if key in ("SubnetMovingPrice", "RootProp") else DRAIN if key in PENDINGS else PRE
            missing = {107} if key in PENDINGS else ()
            if key == "RootProp":
                missing = set(step[phase]["subnets"]) - {0, 57, 109, 131}
                self.compare(queue_step, b, key, phase, {107})
            self.compare(step, b, key, phase, missing)
        self.compare(step, b, "SubnetEmissionEnabled", PRE)
        self.assertEqual(step[DRAIN]["globals"]["MaxEpochsPerBlock"], b["globals"][PALLET+"MaxEpochsPerBlock"])
        for key in ("Tempo", "LastEpochBlock", "PendingEpochAt", "SubnetEpochIndex", "BlocksSinceLastStep"):
            self.compare(step, b, key, DRAIN, {107} if key == "BlocksSinceLastStep" else ())
        self.compare(step, b, "LastMechansimStepBlock", STEP, {107})
        self.assertEqual(step["epoch_gamma"]["conversions"], [])
        entries = [[n, t, int(value)] for n, row in step[STEP]["subnets"].items()
                   for t, value in row["UnconvertedGammaEmission"].items()]
        self.assertEqual(entries, [[93, 28, 539_999_846]])
        self.assertEqual(entries, audit["unconverted_gamma_emission"]["entries"])
        for phase in (OBSERVED, PRE, DRAIN):
            self.assertEqual(step[phase]["subnets"][93]["UnconvertedGammaEmission"], {28: "539999846"})
        self.assertEqual(audit["events"]["count"], 218)
        self.assertEqual(audit["events"]["by_name"].get("SubtensorModule.BasketDeposited", 0), 0)
        self.assertNotIn("SubtensorModule.GammaEmissionMinted", audit["events"]["by_name"])
        self.assertEqual(p["subnets"]["107"][PALLET+"SubnetGammaEmission"], [])

    def test_pair3_consistency_branches_then_compare_to_observation(self):
        """cb/run_coinbase.rs:499-548,553-577. Evaluate both potential Keys results before inspecting the child."""
        _, b, _, _, seed, strict = self.pairs["pair3"]
        branch = {ok: advance_block(seed["parent"], **seed["options"], consistency_witness={107: ok})
                  for ok in (False, True)}
        self.assertIn("missing", strict["epoch"]["statuses"][107])
        fired = branch[True]
        self.assertEqual(fired["epoch"]["statuses"][107], "drained")
        self.assertEqual(branch[False]["epoch"]["statuses"][107], "inconsistent Keys")
        for key, phase in (("LastMechansimStepBlock", STEP), ("BlocksSinceLastStep", DRAIN)):
            self.assertNotEqual(branch[False][phase]["subnets"][107][key], b["subnets"]["107"][PALLET+key])
        amounts = (147_600_823_680, 108_136_530_224, 39_464_293_328, 64_798_351_920)
        for k, amount in zip(PENDINGS, amounts):
            self.assertEqual(strict[PRE]["subnets"][107][k], str(amount))
            self.assertEqual(fired["epoch"]["drained_rao"][107][k], str(amount))
            self.assertEqual(branch[False][DRAIN]["subnets"][107][k], str(amount))
            self.compare(fired, b, k, DRAIN)
        for k in ("LastEpochBlock", "PendingEpochAt", "SubnetEpochIndex", "BlocksSinceLastStep"):
            self.compare(fired, b, k, DRAIN)
        self.compare(fired, b, "LastMechansimStepBlock", STEP)
        for k in ("SubnetAlphaOut", "TotalAlphaIssuance", "AlphaBurned", "AlphaRecycled", "MinerBurned", "RootProp"):
            self.assertIn("missing", fired[STEP]["subnets"][107][k])
