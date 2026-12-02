"""Price-drop simulation: where each pool's price goes over the next 1, 7 and 28 days.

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

from .emission import DEFAULT_VALIDATOR_SHARE, emission_for_issuance, subnet_emissions
from .model import Snapshot, Subnet

BLOCKS_PER_DAY = 7200
HORIZON_DAYS = (1, 7, 28)


@dataclass
class Drops:
    """Price drop in percent after 1, 7 and 28 days."""
    root: tuple[float, float, float]           # root selling only
    root_and_miners: tuple[float, float, float]  # root and miners selling


def _run(snap: Snapshot, s: Subnet, tao_emission: float, root_sells: bool,
         miners_sell: bool, step: int, gamma_buy_tao: float = 0.0) -> tuple[float, float, float]:
    tao, alpha = s.tao, s.alpha_in
    if not alpha or not tao:
        return (0.0, 0.0, 0.0)
    start = tao / alpha
    issuance = s.alpha_issuance
    weighted_root = snap.root_tao * snap.tao_weight
    price_factor = s.pool_price / start  # Balancer weight ratio, about 1
    validator_slot, miner_slot = s.weights[3], s.weights[4]
    miner_keep = miner_slot * (1 - min(s.miner_burned, 1.0))

    out = []
    block, checkpoints = 0, [d * BLOCKS_PER_DAY for d in HORIZON_DAYS]
    while checkpoints:
        alpha_out = emission_for_issuance(issuance)
        rp = weighted_root / (weighted_root + issuance)
        price = price_factor * tao / alpha

        # 1. injection at the current price, capped
        alpha_in = min(tao_emission / price, rp * alpha_out)
        excess = tao_emission - alpha_in * price
        ratio = tao / alpha
        alpha += alpha_in * step
        tao = alpha * ratio
        # 2. chain buy with the excess τ, and gamma buys from other subnets (both remove α)
        if excess > 0 or gamma_buy_tao > 0:
            k = tao * alpha
            tao += (max(excess, 0.0) + gamma_buy_tao) * step
            alpha = k / tao
        # 3. sales into the pool
        sold = alpha_out * s.gamma_share
        if root_sells:
            sold += alpha_out * min(DEFAULT_VALIDATOR_SHARE * rp, validator_slot)
        if miners_sell:
            sold += alpha_out * miner_keep
        if sold:
            k = tao * alpha
            alpha += sold * step
            tao = k / alpha

        issuance += (alpha_in + alpha_out) * step
        block += step
        if block >= checkpoints[0]:
            checkpoints.pop(0)
            out.append(100 * (1 - (tao / alpha) / start))
    return tuple(out)


def gamma_tao(snap: Snapshot) -> dict[int, float]:
    """τ per block each subnet receives from gamma buys (its α bought and burned), at current prices."""
    out: dict[int, float] = {}
    for s in snap.subnets.values():
        for target, share in s.gamma:
            out[target] = out.get(target, 0.0) + s.alpha_out_emission * share * s.pool_price
    return out


def price_drops(snap: Snapshot, netuids: list[int], root_sells: bool, step: int = 20) -> dict[int, Drops]:
    emissions = subnet_emissions(snap)
    gamma_buys = gamma_tao(snap)
    result = {}
    for n in netuids:
        s, e, g = snap.subnets[n], emissions.get(n, 0.0), gamma_buys.get(n, 0.0)
        result[n] = Drops(
            root=_run(snap, s, e, root_sells, False, step, g),
            root_and_miners=_run(snap, s, e, root_sells, True, step, g),
        )
    return result
