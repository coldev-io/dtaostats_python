"""Per-subnet figures of one block: dtaostats.io's columns and the new ones.

Notation (all in TAO / alpha): T = SubnetTAO, A = SubnetAlphaIn, O = SubnetAlphaOut,
P = SubnetProtocolAlpha, S = TotalAlphaStaked, H = S + P (alpha held), q = the balancer's
TAO weight. The closed forms of dtaostats.io are kept where its definitions still hold.
"""
from __future__ import annotations

import math

from . import exact
from .fixed import U64F64, U96F32

E9 = 1e9
DTAO_LAUNCH_BLOCK = 4_920_350
U64_MAX = (1 << 64) - 1
V0 = exact.DEFAULT_VALIDATOR / U64_MAX  # 0.4100023: the default validator share
# dtaostats.io adds these to SubnetAlphaOut (a launch-era correction the chain has since
# made itself in migrate_fix_rao_alpha_out_accounting). Only used with ALPHA_OUT=site.
SITE_ALPHA_OUT_PATCH = {**{n: 17_473.0 for n in range(1, 65)}, 65: 4_950.0, 66: 2_003.0}


def _ratio(a: float, b: float) -> float:
    return a / b if b else 0.0


def dereg_excess(T: float, A: float, H: float, q: float) -> float:
    """TAO a buyer could take out by buying alpha until the pool price meets the
    liquidation value T'/H' (dtaostats.io's tao_dereg_excess), on the balancer pool."""
    if A <= H or T <= 0:
        return 0.0
    r = (1.0 - q) / q
    a = (A - r * H) / (1.0 + r)
    if a <= 0 or a >= A:
        return 0.0
    Tp = T * (A / (A - a)) ** r
    return max(a * Tp / (H + a) - (Tp - T), 0.0)


def network_to_prune(snap: dict) -> int | None:
    """get_network_to_prune: lowest moving price among subnets past immunity; ties to
    the earliest registration."""
    block = snap["block"]
    imm = snap["globals"]["immunity_period"]
    best = None
    for n in sorted(snap["subnets"]):
        if n == 0:
            continue
        s = snap["subnets"][n]
        if block < s["registered_at"] + imm:
            continue
        key = (exact.moving_price_u64f64(s), s["registered_at"])
        if best is None or key < best[0]:
            best = (key, n)
    return None if best is None else best[1]


def dereg_markers(snap: dict, prune: int | None) -> dict[int, str]:
    """"now" for the subnet the chain prunes next (get_network_to_prune). An immune subnet
    whose moving price is already below that one's gets the hours until its immunity ends
    ("9.3H", "16H"): it becomes the candidate then unless its price recovers."""
    out: dict[int, str] = {}
    if prune is None:
        return out
    out[prune] = "now"
    block = snap["block"]
    imm = snap["globals"]["immunity_period"]
    bar = exact.moving_price_u64f64(snap["subnets"][prune])
    for n, s in snap["subnets"].items():
        if n in (0, prune) or s["first_emission"] is None:
            continue
        left = s["registered_at"] + imm - block
        if left > 0 and exact.moving_price_u64f64(s) < bar:
            hours = left * 12 / 3600
            out[n] = f"{hours:.1f}H" if hours < 10 else f"{hours:.0f}H"
    return out


def _locked_total(state: dict, rows: dict) -> float:
    total = 0.0
    for n in rows:
        s = state["subnets"][n]
        T, A = s["tao_in"] / E9, s["alpha_in"] / E9
        P = s["protocol_alpha"] / E9
        H = s["alpha_staked"] / E9 + P
        total += _ratio(T * A, A + H - P)
    return total


def block_flows(snap: dict) -> dict:
    """The emission terms of the next block, from this block's state (exact model)."""
    rep = exact.block_step(snap)
    return rep


def subnet_rows(snap: dict, alpha_out_mode: str = "chain") -> dict[int, dict]:
    """Current-state figures for every started non-root subnet."""
    g = snap["globals"]
    subs = snap["subnets"]
    root_tao = subs[0]["tao_in"] / E9 if 0 in subs else 0.0
    tw = g["tao_weight"] / U64_MAX
    x_root = root_tao * tw
    refund_block = g["refund_deploy_block"]
    flows = block_flows(snap)
    prune = network_to_prune(snap)
    dereg_marks = dereg_markers(snap, prune)
    rows = {}
    for n in sorted(subs):
        s = subs[n]
        if n == 0 or s["first_emission"] is None:
            continue  # root, and subnets not started yet, are not listed (as on dtaostats.io)
        T = s["tao_in"] / E9
        A = s["alpha_in"] / E9
        O_chain = s["alpha_out"] / E9
        O = O_chain + (SITE_ALPHA_OUT_PATCH.get(n, 0.0) if alpha_out_mode == "site" else 0.0)
        P = s["protocol_alpha"] / E9
        S = s["alpha_staked"] / E9
        H = S + P
        q = s["balancer_quote"] / 1e18
        price = _ratio(T, A)
        trading = (1.0 - q) / q * T / A if A else 0.0
        sold = A + H - P
        tao_locked = _ratio(T * A, sold)
        low_price = _ratio(tao_locked, sold)
        eq_price = _ratio(T * A, ((A + H) / 2) ** 2)
        liq_price = _ratio(T, H) if s["registered_at"] <= refund_block else _ratio(T, A + H)
        root_prop = _ratio(x_root, x_root + A + O + s["alpha_reservoir"] / E9)
        ew = list(s["emission_weights"]) + [0] * 5
        v_slot = ew[3] / U64_MAX
        root_cut = min(V0 * root_prop, v_slot)
        a_em = s["alpha_out_emission"] / E9
        staker_alpha_day = 7200 * a_em * (v_slot - root_cut)
        y_day = 100 * _ratio(staker_alpha_day, S)
        miner_burned = min(s["miner_burned"] / 2**32, 1.0)
        f = flows["subnets"].get(n, {})
        rows[n] = {
            "netuid": n,
            "registered_at": max(s["registered_at"], DTAO_LAUNCH_BLOCK),
            "registered_at_block": s["registered_at"],
            "price": price,
            "trading_price": trading,
            "low_price": low_price,
            "eq_price": eq_price,
            "tao_in": T,
            "alpha_in": A,
            "alpha_out": O,
            "alpha_held": H,
            "alpha_protocol": P,
            "alpha_staked": S,
            "alpha_burned": O - H,
            "alpha_burned_counter": s["alpha_burned"] / E9,
            "alpha_recycled_counter": s["alpha_recycled"] / E9,
            "alpha_ratio": _ratio(A, H),
            "tao_locked": tao_locked,
            "tao_dereg_excess": dereg_excess(T, A, H, q),
            "liq_price": liq_price,
            "root_prop": root_prop,
            "yield_day": y_day,
            "miner_burned": miner_burned,
            "burnpct": 0.41 * miner_burned,
            "moving_price": s["moving_price"] / 2**32 if s["mechanism"] == 1 else 1.0,
            "fast_moving_price": None if s["fast_price"] is None else s["fast_price"] / 2**64,
            "emission_weights": {
                "burn": ew[0] / U64_MAX, "recycle": ew[1] / U64_MAX, "owner": ew[2] / U64_MAX,
                "validator": v_slot, "miner": ew[4] / U64_MAX,
                "gamma": {str(t): v / U64_MAX for t, v in s["gamma_shares"]},
            },
            "root_share": root_cut,
            "tempo": s["tempo"],
            "emitting": n in flows["subnets"],
            "emission_enabled": s["emission_enabled"],
            "dereg": dereg_marks.get(n, ""),
            "immune_until": s["registered_at"] + g["immunity_period"],
            "emission_share": U64F64.to_float(f.get("share", 0)),
            "tao_emission": f.get("tao_emission", 0) / 2**32 / E9,
            "tao_injected": f.get("tao_injected", 0) / E9,
            "alpha_injected": f.get("alpha_injected", 0) / E9,
            "chain_buy_tao": f.get("chain_buy_tao", 0) / E9,
            "chain_buy_alpha": f.get("chain_buy_alpha", 0) / E9,
            "alpha_emission": f.get("alpha_emission", 0) / E9,
            "root_alpha": f.get("root_alpha", 0) / E9,
            "staker_alpha": f.get("validator_alpha", 0) / E9,
            "miner_alpha": f.get("miner_alpha", 0) / E9,
            "symbol": s.get("token_symbol", ""),
        }
    totals = {
        "block_emission": flows["emission"] / E9,
        "root_sell": flows["root_sell"],
        "sum_moving_prices": sum(r["moving_price"] for r in rows.values() if r["emitting"]),
        "emission_gate_bar": U64F64.to_float(flows["state"]["globals"]["gate_bar"]),
        "dereg_next": prune,
        "chain_buy_tao": sum(r["chain_buy_tao"] for r in rows.values()),
        "tao_injected": sum(r["tao_injected"] for r in rows.values()),
        "root_alpha_tao": sum(r["root_alpha"] * r["price"] for r in rows.values()),
        "tao_in_total": sum(r["tao_in"] for r in rows.values()),
        "tao_locked_total": sum(r["tao_locked"] for r in rows.values()),
    }
    # The four footer figures of dtaostats.io, under the names the Part 1 frontend reads
    # (TAO per block): emission, root selling, burned as alpha, increase of locked TAO.
    burned = 0.0
    for n, r in rows.items():
        s = subs[n]
        ew = list(s["emission_weights"]) + [0] * 5
        withheld = ew[4] / U64_MAX * r["miner_burned"]
        gamma = sum(v for _, v in s["gamma_shares"]) / U64_MAX
        burned += r["price"] * r["alpha_emission"] * (ew[0] / U64_MAX + ew[1] / U64_MAX + withheld + gamma)
    totals["emission"] = flows["emission"] / E9
    totals["root_selling"] = totals["root_alpha_tao"] if flows["root_sell"] else 0.0
    totals["burned"] = burned
    totals["locked_increase"] = _locked_total(flows["state"], rows) - totals["tao_locked_total"]
    return {"rows": rows, "totals": totals, "next_state": flows["state"]}


def add_forecast(rows: dict[int, dict], fc: dict | None, horizons_days: list[int]) -> None:
    """Fill the price-drop and yield columns from a finished forecast (or None)."""
    for n, r in rows.items():
        y = r["yield_day"]
        r["yield_week"] = 7 * y
        r["yield_4week"] = 28 * y
        r["yield_year"] = 365.25 * y
        r["price_drop"] = {}
        r["est_price_drop"] = {}
        r["yield_pct"] = {str(d): d * y for d in horizons_days}
        drops = (fc or {}).get("drop", {})
        est = (fc or {}).get("est_drop", {})
        for d in sorted(set(horizons_days) | {28}):
            r["price_drop"][str(d)] = drops.get(d, {}).get(n)
            r["est_price_drop"][str(d)] = est.get(d, {}).get(n)
        d28 = r["price_drop"]["28"]
        e28 = r["est_price_drop"]["28"]
        y28 = r["yield_4week"]
        r["net_yield_4week"] = None if d28 is None else ((1 + y28 / 100) * (1 - d28 / 100) - 1) * 100
        r["est_yield_4week"] = None if e28 is None else ((1 + y28 / 100) * (1 - e28 / 100) - 1) * 100
        r["scenarios"] = {}
        for name, by_day in ((fc or {}).get("scenarios") or {}).items():
            drops_n = {str(d): by_day.get(d, {}).get(n) for d in sorted(set(horizons_days) | {28})}
            s28 = drops_n["28"]
            r["scenarios"][name] = {
                "price_drop_pct": drops_n,
                "net_yield_4week": None if s28 is None else ((1 + y28 / 100) * (1 - s28 / 100) - 1) * 100,
            }


def drops_from_run(run: dict, horizons_blocks: dict[int, int]) -> dict[int, dict[int, float]]:
    """{days: {netuid: drop%}} from forecast.run output; horizons_blocks maps days->blocks."""
    p0 = run["prices"][0]
    out = {}
    for days, blocks in horizons_blocks.items():
        p = run["prices"][blocks]
        out[days] = {n: (100.0 * (1.0 - p[n] / p0[n]) if p0[n] else None) for n in p0}
    return out


def isfinite(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)
