import json
import math
import sys
import unittest
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from time import perf_counter

from dtaostats.chain.capture import captured_inputs
from dtaostats.chain.fixed import Q32
from dtaostats.chain.forecast import HORIZONS, SCENARIOS, _metrics, _opening, _sale, run_scenario
from dtaostats.chain.sim import PENDINGS, _light_payout, advance_block, simulate_yield
from tests.test_closure import FIX, PALLET, load_pair


def _day_twice(scenario):
    """C1 at golden 2, using identical parent bytes and independent pure calls (cb/block_step.rs:13-38)."""
    p, _, addon, _ = load_pair("golden2")
    parent = captured_inputs(p, addon)["parent"]
    free = {int(n): v for n, v in addon["pot_free_rao"].items()}
    start = perf_counter()
    first = run_scenario(parent, scenario, (7200,), pot_free=free)
    elapsed = perf_counter() - start
    second = run_scenario(parent, scenario, (7200,), pot_free=free)
    a = json.dumps(first, sort_keys=True, allow_nan=False).encode()
    b = json.dumps(second, sort_keys=True, allow_nan=False).encode()
    return a == b, first["audit"], len(first["horizons"]), first["horizons"][1]["7200"], elapsed


def validate(value, definition, defs):
    """The object, local $ref and finite-number vocabulary of tests/fixtures/forecast-cells.schema.json."""
    if "$ref" in definition:
        prefix = "#/$defs/"
        assert definition["$ref"].startswith(prefix)
        validate(value, defs[definition["$ref"][len(prefix):]], defs)
    elif definition["type"] == "number":
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("expected finite JSON number")
    elif definition["type"] == "object":
        keys = set(value) if isinstance(value, dict) else set()
        if not set(definition["required"]) <= keys or keys-set(definition["properties"]):
            raise ValueError("missing or unexpected schema property")
        for key in keys:
            validate(value[key], definition["properties"][key], defs)
    else:
        raise ValueError("unexpected schema vocabulary")


class ForecastTests(unittest.TestCase):
    def test_explicit_and_light_legs(self):
        """cb/run_coinbase.rs:749-779,829-892. Explicit per-leg totals take precedence."""
        row = dict(zip(PENDINGS, (101, 42, 17, 9))) | {"MinerBurned": Q32//4}
        for mode, recycle, burn in (("Recycle",25,0), ("Burn",0,25), (None,0,25), (0,0,25), (1,25,0)):
            legs, labels = _light_payout(row | {"RecycleOrBurn": mode}, {})
            self.assertEqual((legs["server_paid_rao"],legs["recycled_rao"],legs["burned_rao"]), (76,recycle,burn))
            self.assertTrue(all(v=="SIMULATED light aggregate" for v in labels.values()))
        real = dict(server_paid_rao=63, validator_paid_rao=44, root_paid_rao=15, owner_paid_rao=9,
                    recycled_rao=4, burned_rao=34)
        legs, labels = _light_payout(row, real)
        self.assertEqual({k:legs[k] for k in real}, real)
        self.assertTrue(all(labels[k]=="EXPLICIT" for k in real))
        zero, _ = _light_payout(row, {"total_incentive_rao": 0})
        self.assertEqual((zero["server_paid_rao"],zero["validator_paid_rao"]),(0,143))
        p, _, addon, _ = load_pair("golden2")
        seed = captured_inputs(p, addon)
        model = _opening(seed["parent"], addon["pot_free_rao"])
        model["subnets"][72]["PendingEpochAt"] = model["number"]+1
        opts = seed["options"] | dict(light=True, flush_recycled={}, no_late_writes=True)
        full = advance_block(model, **opts)
        compact = advance_block(model, **opts, compact=True)
        self.assertEqual(compact["next_state"]["subnets"],full["next_state"]["subnets"])
        self.assertEqual({n: {k: str(v) for k,v in legs.items()} for n,legs in compact["payouts"].items()},
                         full["epoch"]["payouts"])
        self.assertEqual(compact["leg_labels"],full["epoch"]["leg_labels"])

    def test_day_network_conservation_and_determinism(self):
        """C1. Three independent processes use local pipes. Each repeats its entire 7,200-block trajectory."""
        with ProcessPoolExecutor(max_workers=3) as pool:
            runs = list(pool.map(_day_twice, SCENARIOS))
        for identical, audit, count, _, elapsed in runs:
            self.assertTrue(identical)
            self.assertEqual((count, audit["blocks"], audit["subnet_blocks"]), (128,7200,7200*131))
            self.assertEqual(audit["minted"], audit["credited"]+audit["recycled"]+audit["burned"])
            self.assertGreater(audit["unassigned_split_rao"], 0)
            self.assertEqual(audit["unassigned_epoch_rao"], 0)
        self.assertEqual(len({x[3]["price_drop_pct"] for x in runs}), 3)
        print("7,200-block seconds:", ", ".join(f"{s} {v[4]:.2f}" for s,v in zip(SCENARIOS,runs)))

    def test_synthetic_root_and_miner_cash(self):
        """claim_root.rs:886-911,951-961,2361-2366; stake_utils.rs:1052-1091,1135-1160."""
        p, _, addon, _ = load_pair("golden2")
        seed = captured_inputs(p, addon)
        state = _opening(seed["parent"], addon["pot_free_rao"])
        root = state["subnets"][0]
        base = root["SubnetTAO"]
        stake = state["globals"]["TotalStake"]
        args = (p["number"],state,1,10**9)
        self.assertEqual(_sale(*args,True),(0,0))
        proceeds = root["SubnetTAO"]-base
        self.assertEqual(proceeds,5_291_013)
        self.assertEqual(state["globals"]["TotalStake"],stake)
        self.assertEqual(state["gamma_context"]["free_rao"][0],addon["pot_free_rao"]["0"]+proceeds)
        self.assertEqual(_sale(*args,False),(0,0))
        balances = state["gamma_context"]["free_rao"]
        self.assertGreater(balances["author"],500)
        self.assertGreater(balances["miners"],500)
        self.assertEqual(stake-state["globals"]["TotalStake"],balances["miners"]+balances["author"]-1000)
        state["gamma_context"]["author"] = None
        burned = state["subnets"][1]["AlphaBurned"]
        self.assertEqual(_sale(*args,False),(0,0))
        self.assertGreater(state["subnets"][1]["AlphaBurned"],burned)
        state["subnets"][1]["SubnetTAO"]=999_999
        before=state["subnets"][1]["AlphaBurned"]
        self.assertEqual(_sale(*args,True),(0,1))
        self.assertEqual(state["subnets"][1]["AlphaBurned"],before+10**9)
        self.assertEqual(_sale(*args,False),(10**9,0))

    def test_root_chunking_and_claim_scope(self):
        """claim_root.rs:886-905,946-961,2179-2246,2361-2388. A second origin cannot undo a modelled sale."""
        p,_,a,_ = load_pair("golden2")
        state = _opening(captured_inputs(p,a)["parent"],a["pot_free_rao"])
        row = state["subnets"][1]
        row.update(SubnetAlphaIn=10**6, SubnetAlphaOut=2*10**9, SubnetTAO=10**14, SwapBalancer=5*10**17)
        state["gamma_context"]["free_rao"][1] = 10**14+500
        root = state["subnets"][0]["SubnetTAO"]
        self.assertEqual(_sale(p["number"],state,1,1_000_000_001,True), (0,0))
        proceeds = 99_900_099_900_198
        self.assertEqual(state["subnets"][0]["SubnetTAO"]-root,proceeds)
        self.assertEqual(state["subnets"][1]["SubnetAlphaIn"],1_001_000_001)
        state["gamma_context"]["free_rao"][2] = 500
        self.assertEqual(_sale(p["number"],state,2,10**9,True), (10**9,0))
        self.assertEqual(state["subnets"][0]["SubnetTAO"]-root,proceeds)

    def test_network_guard(self):
        """The network guard of tests/conftest.py: synthetic audit events exercise it without a socket or DNS
        lookup."""
        for name in ("socket.__new__", "socket.getaddrinfo","urllib.Request"):
            with self.assertRaisesRegex(RuntimeError, "^network guard: "):
                sys.audit(name)

    def test_public_contract_at_full_horizons(self):
        """Every scenario at every default horizon, in the forecast cells' schema, and yield_4wpct is root_miner's
        4-week estimate. Run all 604,800 steps on a two-row network."""
        p, _, addon, _ = load_pair("golden2")
        parent = captured_inputs(p, addon)["parent"]
        row = parent["subnets"]["1"] | {PALLET+"SubnetEmissionEnabled":False, PALLET+"SubnetMovingPrice":2*Q32}
        parent = parent | {"subnets":{"0":parent["subnets"]["0"],"1":row}}
        result = simulate_yield(parent)
        self.assertEqual(set(result["rows"]), {"sn1"})
        row = result["rows"]["sn1"]
        self.assertEqual(result["yield_base"][1]["evidence"],"captured: empty map")
        defs = json.loads((FIX/"forecast-cells.schema.json").read_bytes())["$defs"]
        validate(row["sim"], defs["sim"], defs)
        for k, v in row["observed"].items():
            validate(v, defs["observed"]["properties"][k], defs)
        self.assertEqual(row["yield_4wpct"],row["sim"]["root_miner"]["201600"]["est_yield_pct"])
        root = row["sim"]["root"]["201600"]
        fpy = row["observed"]["yield_per_4week"]
        self.assertAlmostEqual(root["net_yield_pct"],(100+fpy)*(1-root["price_drop_pct"]/100)-100)
        miner = row["sim"]["root_miner"]["201600"]
        self.assertAlmostEqual(miner["est_yield_pct"],(100+fpy)*(1-miner["price_drop_pct"]/100)-100)
        self.assertAlmostEqual(fpy,28*row["observed"]["yield_per_day"])
        for bad in (None,True,float("inf")):
            root["net_yield_pct"]=bad
            with self.assertRaises(ValueError):
                validate(row["sim"], defs["sim"], defs)
        with self.assertRaises(ValueError):
            validate({}, defs["sim"], defs)

    def test_percentages_preserve_sign_and_legacy_basis(self):
        """Initial held and initial weighted price are the two denominators."""
        fpy = Fraction(14, 1)
        a = _metrics(1,10,3,2,fpy,"root",HORIZONS[-1])
        self.assertEqual(a, dict(alpha_yield_pct=10,price_drop_pct=-50,net_yield_pct=71))
        miner = _metrics(1,10,3,2,fpy,"root_miner",HORIZONS[-1])
        self.assertEqual(miner, dict(alpha_yield_pct=10,price_drop_pct=-50,est_yield_pct=71))
