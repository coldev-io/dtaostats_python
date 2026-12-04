"""Stand-ins for the chain forecast (dtaostats.forecast.runner.chain_run, which calls
dtaostats.chain.forecast.forecast), with its arguments, its checkpoint calls and the parts of its result the runner
reads, for the runner and loop tests. Each is a module-level function (the runner's child processes import it by
name): fast returns at once; gated holds before each horizon until the test creates the file <gate>/<horizon> (at
most GATE_SECONDS, then it fails); failing raises at its second horizon; crashing ends its process at its second
horizon with no result; stepped returns at once and names the keyword arguments it got in its assumptions. Each
takes step_k as chain_run does."""

import os
import time

from dtaostats.chain.forecast import SCENARIOS

GATE_SECONDS = 60.0
FOUR_WEEKS = 201600


def listed(parent):
    """The netuids the forecast gives rows: started, non-root subnets."""
    return [int(n) for n, row in parent["subnets"].items()
            if n != "0" and row["SubtensorModule.NetworksAdded"]
            and (row["SubtensorModule.FirstEmissionBlockNumber"] is not None or row["SubtensorModule.SubtokenEnabled"])]


def cells(scenario, horizon, netuid):
    """Made-up numbers, different per scenario, horizon and netuid, with the forecast's keys."""
    values = {"alpha_yield_pct": horizon / 1000 + netuid / 10**6,
              "price_drop_pct": SCENARIOS.index(scenario) + horizon / 10**6 + netuid / 10**4}
    if horizon == FOUR_WEEKS and scenario != "none":
        values["net_yield_pct" if scenario == "root" else "est_yield_pct"] = 10 + SCENARIOS.index(scenario) + netuid
    return values


def root_sell(scenario, horizon):
    return horizon / 10**5 if scenario == "root" else None


def _result(parent, scenario, horizons):
    rows = listed(parent)
    result = {
        "meta": {"sim_block": parent["number"], "horizons": list(horizons)}, "phase": "SIMULATED",
        "scenario": scenario,
        "rows": {n: {"sim": {scenario: {str(h): cells(scenario, h, n) for h in horizons}},
                     "observed": {"yield_per_4week": 2.0 + n / 100}} for n in rows},
        "labels": {n: {"s0_rao": "1", "gamma_arrear_rao": "0", "evidence": "captured: empty map",
                       "uncaptured": ["RecycleOrBurn"], "undefined": []} for n in rows},
        "assumptions": ("a stand-in forecast",), "first_flush": "model: no recycle",
    }
    if scenario == "root":
        result["checkpoint_totals"] = {str(h): {"root_sell_tao_per_block": root_sell(scenario, h)} for h in horizons}
        result["totals"] = {"root_sell_tao_per_block": root_sell(scenario, 7200) if 7200 in horizons else None}
    return result


def _reach(parent, scenario, horizon, checkpoint):
    if checkpoint is not None:
        checkpoint(horizon, {n: cells(scenario, horizon, n) for n in listed(parent)}, root_sell(scenario, horizon))


def fast(parent, scenario, horizons, checkpoint=None, step_k=1):
    for horizon in horizons:
        _reach(parent, scenario, horizon, checkpoint)
    return _result(parent, scenario, horizons)


def gated(parent, scenario, horizons, checkpoint=None, gate=None, step_k=1):
    for horizon in horizons:
        deadline = time.monotonic() + GATE_SECONDS
        while not os.path.exists(os.path.join(gate, str(horizon))):
            if time.monotonic() > deadline:
                raise TimeoutError(f"gate {horizon} never opened")
            time.sleep(0.02)
        _reach(parent, scenario, horizon, checkpoint)
    return _result(parent, scenario, horizons)


def failing(parent, scenario, horizons, checkpoint=None, step_k=1):
    _reach(parent, scenario, horizons[0], checkpoint)
    if len(horizons) > 1:
        raise ArithmeticError(f"a stand-in fault in {scenario}")
    return _result(parent, scenario, horizons)


def crashing(parent, scenario, horizons, checkpoint=None, step_k=1):
    _reach(parent, scenario, horizons[0], checkpoint)
    if len(horizons) > 1:
        os._exit(3)
    return _result(parent, scenario, horizons)


def stepped(parent, scenario, horizons, checkpoint=None, **kwargs):
    result = fast(parent, scenario, horizons, checkpoint)
    result["assumptions"] = (f"kwargs {sorted(kwargs.items())}",)
    return result
