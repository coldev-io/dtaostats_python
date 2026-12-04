# FF build: facts about the golden2 opening state that the step design depends on. Read only.
# Usage: python3 -I -B ffinspect.py <repo>
import collections
import json
import sys

sys.path.insert(0, sys.argv[1])
from tests.test_closure import load_pair  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.chain.forecast import _opening  # noqa: E402

p, _, addon, _ = load_pair("golden2")
parent = captured_inputs(p, addon)["parent"]
free = {int(n): v for n, v in addon["pot_free_rao"].items()}
state = _opening(parent, free)
rows, g = state["subnets"], state["globals"]
out = {"number": state["number"], "subnets": len(rows)}
c = collections.Counter
out["tempo"] = dict(c(r["Tempo"] for r in rows.values()))
out["consensus"] = dict(c(str(r.get("SubnetEpochConsensus")) for r in rows.values()))
out["mechanism"] = dict(c(r["SubnetMechanism"] for r in rows.values()))
out["gamma_sources"] = [n for n, r in rows.items() if r["SubnetGammaEmission"]]
out["gamma_enabled_targets"] = sum(1 for r in rows.values() if r.get("SubnetGammaEnabled"))
out["pending_epoch_at_nonzero"] = {n: r["PendingEpochAt"] for n, r in rows.items() if r["PendingEpochAt"]}
out["bsls_gt_tempo"] = {n: (r["BlocksSinceLastStep"], r["Tempo"]) for n, r in rows.items() if r["BlocksSinceLastStep"] > r["Tempo"]}
out["since_last_epoch_ge_tempo"] = {n: state["number"] + 1 - r["LastEpochBlock"] for n, r in rows.items()
                                    if r["Tempo"] and state["number"] + 1 - r["LastEpochBlock"] >= r["Tempo"]}
out["networks_added"] = sum(1 for r in rows.values() if r["NetworksAdded"])
out["first_emission_none"] = [n for n, r in rows.items() if r["FirstEmissionBlockNumber"] is None]
out["emission_disabled"] = [n for n, r in rows.items() if not r["SubnetEmissionEnabled"]]
out["swap_half"] = sum(1 for r in rows.values() if r["SwapBalancer"] == 5 * 10**17)
out["pal_init"] = dict(c(str(r.get("PalSwapInitialized")) for r in rows.values()))
out["weights_none"] = sum(1 for r in rows.values() if r["SubnetEmissionWeights"] is None)
out["recycle_or_burn"] = dict(c(str(r.get("RecycleOrBurn")) for r in rows.values()))
out["halving_blocks"] = dict(c(r["EMAPriceHalvingBlocks"] for r in rows.values()))
out["fast_none"] = [n for n, r in rows.items() if r["SubnetFastMovingPrice"] is None]
out["gamma_price_zero"] = [n for n, r in rows.items() if r["SubnetGammaPrice"] == 0]
out["first_emission_age_min"] = min(state["number"] - r["FirstEmissionBlockNumber"] for r in rows.values()
                                    if r["FirstEmissionBlockNumber"] is not None)
out["fee_rate"] = dict(c(r["FeeRate"] for r in rows.values()))
gkeys = ("MaxEpochsPerBlock", "EmissionGateBar", "EmissionBarRank", "EmissionBarQuantile", "EmissionGateExponent",
         "SubnetMovingAlpha", "TaoWeight", "GammaEnabled", "TaoUsdPrice", "TotalIssuance", "Balances.TotalIssuance")
out["globals"] = {k: g.get(k) for k in gkeys}
out["globals_keys"] = sorted(g)
out["row_keys"] = sorted(rows[1])
out["epoch_phase"] = {n: (state["number"] + 1 - r["LastEpochBlock"], r["BlocksSinceLastStep"]) for n, r in rows.items()}
out["ctx_keys"] = sorted(state["gamma_context"])
print(json.dumps(out, sort_keys=True, default=str))
