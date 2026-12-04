"""--check: replay a real block from its parent's state and compare with the chain.

For block B, the state at B-1 is read, `exact.block_step` applies B's block hook to it, and
the result is compared value by value with the state the chain stored at B:

* written by the block hook only, so compared on every subnet: the emission counters
  (SubnetTaoInEmission, SubnetAlphaInEmission, SubnetAlphaOutEmission, SubnetExcessTao),
  the pending emissions (server, validator, root, owner, gamma), the moving prices
  (slow, fast, gamma), RootProp, the balancer weight and reservoirs, the epoch schedule
  (LastEpochBlock, BlocksSinceLastStep, PendingEpochAt) and the global EmissionGateBar;
* also changed by the block's transactions, so compared where no trade touched the pool
  in block B (SubnetVolume grew only by the model's chain buy): SubnetTAO, SubnetAlphaIn,
  SubnetAlphaOut, SubnetProtocolAlpha, AlphaAssets.AlphaBurned.

A subnet whose epoch ran in B is compared on everything above except the pool and burn
counters, which the epoch's Yuma payout (burns, recycles) also moves; its gamma conversion is
modelled, so the prices it moves and the target subnet's pool are compared too.
Every compared value is an integer (rao or fixed-point bits): a match is exact.
"""
from __future__ import annotations

import time

from . import chain, exact

HOOK_FIELDS = ["tao_in_emission", "alpha_in_emission", "alpha_out_emission", "excess_tao",
               "pending_server", "pending_validator", "pending_root", "pending_owner",
               "pending_gamma", "moving_price", "fast_price", "gamma_price", "root_prop",
               "balancer_quote", "tao_reservoir", "alpha_reservoir", "last_epoch",
               "blocks_since_step", "pending_epoch_at"]
POOL_FIELDS = ["tao_in", "alpha_in", "alpha_out", "protocol_alpha", "alpha_burned"]


def compare(before: dict, after: dict) -> dict:
    """Model block after['block'] from `before` and compare with `after`."""
    t0 = time.perf_counter()
    rep = exact.block_step(before, after["block"])
    model_s = time.perf_counter() - t0
    st = rep["state"]
    epochs = set(rep["epochs"])
    checked = mismatched = 0
    mismatches = []
    untouched = 0
    per_field: dict[str, list[int]] = {}
    for n in sorted(after["subnets"]):
        if n == 0 or n not in st["subnets"]:
            continue
        m, c, b = st["subnets"][n], after["subnets"][n], before["subnets"][n]
        fields = list(HOOK_FIELDS)
        no_trade = (c["volume"] - b["volume"]) == (m["volume"] - b["volume"])
        if no_trade and n not in epochs:
            fields += POOL_FIELDS
            untouched += 1
        if c.get("unconverted"):
            fields.append("unconverted")
        for f in fields:
            stat = per_field.setdefault(f, [0, 0])
            stat[0] += 1
            checked += 1
            if m[f] != c[f]:
                stat[1] += 1
                mismatched += 1
                mismatches.append({"netuid": n, "field": f, "model": m[f], "chain": c[f]})
    gb_ok = st["globals"]["gate_bar"] == after["globals"]["gate_bar"]
    checked += 1
    if not gb_ok:
        mismatched += 1
        mismatches.append({"netuid": None, "field": "EmissionGateBar",
                           "model": st["globals"]["gate_bar"], "chain": after["globals"]["gate_bar"]})
    per_field["EmissionGateBar"] = [1, 0 if gb_ok else 1]
    flows = rep["subnets"]
    return {
        "block": after["block"],
        "subnets": len([n for n in after["subnets"] if n != 0]),
        "emitting": len(flows),
        "epochs": sorted(epochs),
        "pool_compared": untouched,
        "chain_buys": sum(1 for f in flows.values() if f["chain_buy_tao"] > 0),
        "gate_refresh": after["block"] % exact.EMISSION_BAR_UPDATE_INTERVAL == 0,
        "root_sell": rep["root_sell"],
        "values_checked": checked,
        "mismatches": mismatched,
        "per_field": per_field,
        "details": mismatches[:50],
        "model_seconds": model_s,
        "tao_emitted": rep["emission"],
        "gamma_conversions": [x for x in rep.get("gamma", []) if x["result"]],
    }


def check_blocks(rpc, blocks: list[int], log=print) -> list[dict]:
    out = []
    for b in blocks:
        h0 = chain.block_hash(rpc, b - 1)
        h1 = chain.block_hash(rpc, b)
        before = chain.fetch_snapshot(rpc, h0)
        after = chain.fetch_snapshot(rpc, h1, sorted(before["subnets"]))
        res = compare(before, after)
        res["spec_version"] = after["globals"].get("spec_version")
        out.append(res)
        log(format_result(res))
    return out


def format_result(r: dict) -> str:
    status = "MATCH" if r["mismatches"] == 0 else f"{r['mismatches']} MISMATCHES"
    lines = [
        f"block {r['block']} (spec {r.get('spec_version', '?')}): {status} - "
        f"{r['values_checked']} values on {r['subnets']} subnets, all integers compared exactly",
        f"  emitting {r['emitting']}, chain buys {r['chain_buys']}, epochs {r['epochs'] or 'none'}, "
        f"pool state compared on {r['pool_compared']} subnets untouched by trades, "
        f"gamma conversions {len(r.get('gamma_conversions', []))}, "
        f"gate bar refresh {'yes' if r['gate_refresh'] else 'no'}, root sells {r['root_sell']}, "
        f"model {r['model_seconds'] * 1000:.0f} ms",
    ]
    for d in r["details"][:10]:
        lines.append(f"  sn{d['netuid']} {d['field']}: model {d['model']} chain {d['chain']}")
    return "\n".join(lines)
