"""Per-subnet statistics from a snapshot and the simulation traces.

Definitions follow the columns of dtaostats.io (see docs/model.md), updated
to the current runtime: balancer pool math instead of constant product, the
two dissolution rules, protocol-owned alpha that never sells, and root
dividends that are no longer sold automatically.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .chain import BLOCKS_PER_DAY, ONE_YEAR, Snapshot, Subnet
from .simulate import HORIZONS, FirstBlock, Simulator, Trace


def _pow_ratio(base: float, exponent: float) -> float:
    return base ** exponent if base > 0 else 0.0


def sell_out(s: Subnet, alpha: float) -> float:
    """TAO received for selling ``alpha`` into the pool (no fee)."""
    if alpha <= 0 or s.alpha_in <= 0:
        return 0.0
    wq = s.quote_weight
    return s.tao_in * (1 - _pow_ratio(s.alpha_in / (s.alpha_in + alpha), (1 - wq) / wq))


def buy_cost(s: Subnet, alpha: float) -> float:
    """TAO needed to buy ``alpha`` out of the pool (no fee); inf if impossible."""
    if alpha <= 0:
        return 0.0
    if alpha >= s.alpha_in:
        return math.inf
    wq = s.quote_weight
    return s.tao_in * (_pow_ratio(s.alpha_in / (s.alpha_in - alpha), (1 - wq) / wq) - 1)


def pool_after(s: Subnet, alpha_delta: float) -> tuple[float, float]:
    """(tao, alpha) in the pool after selling (+) or buying (-) alpha."""
    if alpha_delta >= 0:
        return s.tao_in - sell_out(s, alpha_delta), s.alpha_in + alpha_delta
    return s.tao_in + buy_cost(s, -alpha_delta), s.alpha_in + alpha_delta


def spot_of(s: Subnet, tao: float, alpha: float) -> float:
    wq = s.quote_weight
    return (1 - wq) / wq * tao / alpha if alpha > 0 else 0.0


def unfavorable_dereg(snap: Snapshot, s: Subnet) -> bool:
    """Registered after the TAO-in refund change: on dissolution the pool's own
    alpha joins the payout denominator, so holders get y/(x+H) not y/H."""
    return s.registered_at > snap.tao_in_refund_block


def liquidation_price(snap: Snapshot, s: Subnet) -> float:
    held = s.alpha_held
    denom = s.alpha_in + held if unfavorable_dereg(snap, s) else held
    return s.tao_in / denom if denom > 0 else 0.0


def equilibrium(s: Subnet) -> dict | None:
    """Trade after which the pool price equals τ_in / α_held (legacy payout).

    With weights w_q, w_b the price is r⁻¹·y/x (r = w_q/w_b), so price and
    y/H meet when H - d = r·(x + d): d = (H - r·x)/(1 + r). Positive d means
    holders sell into the pool.
    """
    if s.alpha_in <= 0 or s.tao_in <= 0:
        return None
    r = s.quote_weight / (1 - s.quote_weight)
    d = (s.alpha_held - r * s.alpha_in) / (1 + r)
    if d < 0 and -d >= s.alpha_in:
        return None
    tao, alpha = pool_after(s, d)
    return {
        "action": "sell" if d > 0 else "buy",
        "alpha": abs(d),
        "tao": abs(s.tao_in - tao),
        "price": spot_of(s, tao, alpha),
    }


def dereg_excess(snap: Snapshot, s: Subnet) -> float:
    """Best profit (τ) from buying alpha now and being paid out at dissolution.

    Buying ``a`` costs c(a); the pool then holds y + c and pays a/(H + a) of it
    (legacy rule) or a/(x + H) (unfavorable rule, where the denominator does
    not shrink). Maximised numerically; 0 when no purchase is profitable.
    """
    x, y, held = s.alpha_in, s.tao_in, s.alpha_held
    if x <= 0 or y <= 0 or held <= 0:
        return 0.0
    unfavorable = unfavorable_dereg(snap, s)

    def profit(a: float) -> float:
        cost = buy_cost(s, a)
        if not math.isfinite(cost):
            return -math.inf
        denom = (x + held) if unfavorable else (held + a)
        return (y + cost) * a / denom - cost

    lo, hi = 0.0, 0.999 * x
    phi = (math.sqrt(5) - 1) / 2
    c, d = hi - phi * (hi - lo), lo + phi * (hi - lo)
    fc, fd = profit(c), profit(d)
    for _ in range(80):
        if fc > fd:
            hi, d, fd = d, c, fc
            c = hi - phi * (hi - lo)
            fc = profit(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + phi * (hi - lo)
            fd = profit(d)
    return max(0.0, profit((lo + hi) / 2))


def dereg_status(snap: Snapshot, s: Subnet, next_prune: int | None) -> dict:
    age = snap.block - s.registered_at
    immune_left = s.registered_at + snap.network_immunity_period - snap.block
    out = {"next": s.netuid == next_prune, "status": None,
           "age_days": age / BLOCKS_PER_DAY,
           "immune_days_left": max(immune_left, 0) / BLOCKS_PER_DAY}
    if unfavorable_dereg(snap, s):
        out["status"] = "unfavorable"
    elif age < ONE_YEAR:
        out["status"] = "young"
    return out


def next_to_prune(snap: Snapshot) -> int | None:
    """get_network_to_prune: lowest moving price among non-immune subnets,
    ties to the earliest registration."""
    candidates = [s for s in snap.subnets.values()
                  if snap.block >= s.registered_at + snap.network_immunity_period]
    if not candidates:
        return None
    return min(candidates, key=lambda s: (s.moving_price, s.registered_at)).netuid


def _yield(trace: Trace, sample: int, i: int) -> float:
    """Growth of one staked alpha up to a sample point."""
    return math.expm1(trace.staker_growth[sample][i])


def _drop(trace: Trace, sample: int, i: int, price: float) -> float | None:
    """Relative price fall from now to a sample point (negative: it rose)."""
    return 1 - trace.price[sample][i] / price if price > 0 else None


@dataclass
class Results:
    rows: list[dict]
    totals: dict


def _pct(v: float) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return 0.0 if abs(v) < 1e-12 else v * 100


def compute(snap: Snapshot, sim: Simulator, traces: dict[str, Trace],
            first: FirstBlock, horizons: dict[str, int] = HORIZONS) -> Results:
    base = traces["miners_hold"]
    pressure = traces["miners_sell"]
    at = {b: i for i, b in enumerate(base.blocks)}
    prune = next_to_prune(snap)
    rows = []
    for n, s in sorted(snap.subnets.items()):
        i = sim.index[n]
        price = s.price
        held = s.alpha_held
        free = held - s.alpha_protocol           # alpha that holders can sell
        tao_locked = s.tao_in - sell_out(s, free)
        low_price = spot_of(s, tao_locked, s.alpha_in + max(free, 0.0))
        eq = equilibrium(s)
        eq_price = eq["price"] if eq else None
        liq = liquidation_price(snap, s)

        y = {k: _yield(base, at[h], i) if free > 0 else None for k, h in horizons.items()}
        fpy = y.get("four_weeks")
        y["year"] = fpy * 365.25 / 28 if fpy is not None else None
        d = {k: _drop(base, at[h], i, price) for k, h in horizons.items()}
        four_weeks = horizons.get("four_weeks")
        d_pressure = _drop(pressure, at[four_weeks], i, price) if four_weeks in at else None
        d28 = d.get("four_weeks")
        net = (1 + fpy) * (1 - d28) - 1 if None not in (fpy, d28) else None
        est = (1 + fpy) * (1 - d_pressure) - 1 if None not in (fpy, d_pressure) else None

        rows.append({
            "netuid": n,
            "name": s.name,
            "registered_at": s.registered_at,
            "emitting": s.emitting,
            "price": price,
            "moving_price": s.moving_price,
            "dereg": dereg_status(snap, s, prune),
            "low_price": low_price,
            "low_pct": _pct(low_price / price) if price > 0 else None,
            "eq_price": eq_price,
            "tao_in": s.tao_in,
            "alpha_in": s.alpha_in,
            "alpha_out": s.alpha_out,
            "alpha_held": held,
            "alpha_protocol": s.alpha_protocol,
            "alpha_burned": s.alpha_burned,
            "alpha_pending": s.pending,
            "burn_pct": _pct(s.alpha_burned / s.alpha_out) if s.alpha_out > 0 else None,
            "alpha_ratio": s.alpha_in / held if held > 0 else None,
            "mcap": price * (s.alpha_in + held),
            "tao_locked": tao_locked,
            "tao_dereg_excess": dereg_excess(snap, s),
            "liq_price": liq,
            "liq_pct": _pct(liq / price) if price > 0 else None,
            "equilibrium": eq,
            "root_prop": s.root_prop,
            "quote_weight": s.quote_weight,
            "tao_emission": float(first.tao_emission[i]),
            "chain_buy": float(first.excess_tao[i]),
            "alpha_emission": float(first.alpha_emission[i]),
            "gamma_share": float(sim.gamma_share[i]),
            "yield": {k: _pct(v) for k, v in y.items()},
            "price_drop": {k: _pct(v) for k, v in d.items()},
            "net_yield_4w": _pct(net),
            "miner_burn": s.miner_burned * 100,
            "est_yield_4w": _pct(est),
            "price_drop_sell_pressure_4w": _pct(d_pressure),
        })

    prices = np.array([r["price"] for r in rows])
    order = [sim.index[r["netuid"]] for r in rows]
    locked_now = sum(r["tao_locked"] for r in rows)
    totals = {
        "tao_in": float(sum(r["tao_in"] for r in rows)),
        "tao_locked": float(locked_now),
        "emission_per_block": first.emission,
        "chain_buys_per_block": float(first.excess_tao.sum()),
        "root_dividends_per_block": float((first.root_alpha[order] * prices).sum()),
        "root_dividends_paid": first.root_paid,
        "burned_per_block": float((first.burned_alpha[order] * prices).sum()),
        "emission_gate_bar": first.gate_bar,
        "root_stake": snap.root_stake,
        "tao_weight": snap.tao_weight,
    }
    day = horizons.get("day")
    if 0 in at and day in at:
        totals["locked_increase_per_block"] = (
            locked_total(base, at[day]) - locked_total(base, at[0])) / day
    return Results(rows=rows, totals=totals)


def locked_total(trace: Trace, idx: int) -> float:
    """Σ τ left in all pools if every holder sold their (non-protocol) alpha."""
    y, x = trace.tao_in[idx], trace.alpha_in[idx]
    wq, free = trace.quote_weight[idx], np.maximum(trace.free_alpha[idx], 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        left = np.where((x > 0) & (free > 0), y * np.power(x / (x + free), (1 - wq) / wq), y)
    return float(left.sum())
