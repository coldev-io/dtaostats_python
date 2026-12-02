"""Price-drop simulation: where each pool's price goes over the next few days (1, 7 and 28 by default).

Each subnet keeps the τ emission share it has now (the EMA price moves slowly). Every step of
`step` blocks the pool:
  1. gets its τ and α injection at the current price (capped at RootProp × α emission, as on chain),
  2. spends the excess τ on a chain buy (α leaves the pool as protocol α),
  3. takes the sales: root's dividend α (if root sells at all), the subnet's gamma shares
     (α sold to buy and burn other subnets' α), and, for the "est" variant, the miners'
     unburned α,
  4. takes the gamma buys other subnets make on it: τ in, α out and burned.

Gamma is converted once per epoch on chain; here it is spread evenly over the blocks. The τ
a gamma buyer spends is valued at the seller's price at the start, so subnets stay independent.

The pool is treated as constant product. Its Balancer weights stay within a millionth of
50/50, and an injection at the current price leaves the price where it was.
"""

from __future__ import annotations

from dataclasses import dataclass

from .emission import (
    DEFAULT_VALIDATOR_SHARE,
    TOTAL_SUPPLY,
    emission_for_issuance,
    subnet_emissions,
)
from .model import Snapshot, Subnet

BLOCKS_PER_DAY = 7200
DEFAULT_HORIZON_DAYS = (1, 7, 28)


@dataclass
class Drops:
    """Price drop in percent after each horizon, in the order the days were given."""
    root: tuple[float, ...]             # root selling (if it sells) and the other flows
    root_and_miners: tuple[float, ...]  # as above, with the miners selling too


def _halving_guard(alpha_out: float) -> float:
    """Issuance below which `alpha_out` is sure to hold: the next halving, less a margin for rounding."""
    return TOTAL_SUPPLY * (1 - alpha_out / 2) * (1 - 1e-9) if alpha_out else 0.0


def _run(snap: Snapshot, s: Subnet, tao_emission: float, root_sells: bool,
         step: int, gamma_buy_tao: float = 0.0, days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> Drops:
    """Drops for both variants. They share the per-subnet set-up but not the loop: after the first
    step their prices, and so their issuance and α emission, differ. Each step keeps the exact
    arithmetic order of the first version, so the results are the same to the last bit."""
    tao0, alpha0 = s.tao, s.alpha_in
    if not alpha0 or not tao0:
        zeros = (0.0,) * len(days)
        return Drops(zeros, zeros)
    start = tao0 / alpha0
    weighted_root = snap.root_tao * snap.tao_weight
    price_factor = s.pool_price / start  # Balancer weight ratio, about 1
    validator_slot, miner_slot = s.weights[3], s.weights[4]
    miner_keep = miner_slot * (1 - min(s.miner_burned, 1.0))
    gamma_share = s.gamma_share
    buy = gamma_buy_tao > 0
    # With nothing for miners to sell, the second variant is the first: run it once.
    variants = (False, True) if miner_keep else (False,)

    out = []
    for miners_sell in variants:
        tao, alpha, issuance = tao0, alpha0, s.alpha_issuance
        # α emission only changes at a halving: recompute it only near the next one.
        alpha_out = emission_for_issuance(issuance)
        recheck = _halving_guard(alpha_out)
        drops = []
        block, checkpoints = 0, [d * BLOCKS_PER_DAY for d in days]
        next_check = checkpoints[0]
        while True:
            if issuance >= recheck:
                alpha_out = emission_for_issuance(issuance)
                recheck = _halving_guard(alpha_out)
            rp = weighted_root / (weighted_root + issuance)
            price = price_factor * tao / alpha

            # 1. injection at the current price, capped
            alpha_in = tao_emission / price
            cap = rp * alpha_out
            if cap < alpha_in:  # noqa: PLR1730 (conditionals, not min/max calls: 0.3 s a run)
                alpha_in = cap
            excess = tao_emission - alpha_in * price
            ratio = tao / alpha
            alpha += alpha_in * step
            tao = alpha * ratio
            # 2. chain buy with the excess τ, and gamma buys from other subnets (both remove α)
            if excess > 0 or buy:
                k = tao * alpha
                tao += ((0.0 if 0.0 > excess else excess) + gamma_buy_tao) * step  # noqa: FURB136
                alpha = k / tao
            # 3. sales into the pool
            sold = alpha_out * gamma_share
            if root_sells:
                root_cut = DEFAULT_VALIDATOR_SHARE * rp
                sold += alpha_out * (validator_slot if validator_slot < root_cut else root_cut)  # noqa: FURB136
            if miners_sell:
                sold += alpha_out * miner_keep
            if sold:
                k = tao * alpha
                alpha += sold * step
                tao = k / alpha

            issuance += (alpha_in + alpha_out) * step
            block += step
            if block >= next_check:
                checkpoints.pop(0)
                drops.append(100 * (1 - (tao / alpha) / start))
                if not checkpoints:
                    break
                next_check = checkpoints[0]
        out.append(tuple(drops))
    return Drops(out[0], out[-1])


def gamma_tao(snap: Snapshot) -> dict[int, float]:
    """τ per block each subnet receives from gamma buys (its α bought and burned), at current prices."""
    out: dict[int, float] = {}
    for s in snap.subnets.values():
        for target, share in s.gamma:
            out[target] = out.get(target, 0.0) + s.alpha_out_emission * share * s.pool_price
    return out


def price_drops(snap: Snapshot, netuids: list[int], root_sells: bool, step: int = 20,
                days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> dict[int, Drops]:
    """`days` must be ascending and distinct."""
    emissions = subnet_emissions(snap)
    gamma_buys = gamma_tao(snap)
    result = {}
    for n in netuids:
        s, e, g = snap.subnets[n], emissions.get(n, 0.0), gamma_buys.get(n, 0.0)
        result[n] = _run(snap, s, e, root_sells, step, g, days)
    return result
