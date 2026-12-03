"""Per-block emission, ported from subtensor v497 (pallets/subtensor/src/coinbase); v498 left
that folder unchanged.

Floats stand in for the chain's fixed-point types. The one-block replay test checks the
result against what the chain actually emitted in the next block.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .model import Snapshot, Subnet

TOTAL_SUPPLY = 21_000_000.0          # τ (and α per subnet)
DEFAULT_BLOCK_EMISSION = 1.0         # τ before halvings
DEFAULT_VALIDATOR_SHARE = (1 - 11_796 / 65_535) / 2  # (1 - DefaultSubnetOwnerCut) / 2; root gets this times RootProp
GATE_BAR_INTERVAL = 360              # EMISSION_BAR_UPDATE_INTERVAL
I32F32_MIN_POSITIVE = 2.0**-32       # ln() of anything smaller fails in I32F32
I32F32_MAX = 2.0**31


def emission_for_issuance(issuance: float) -> float:
    """block_emission.rs: 1 τ halved once per halving of the remaining supply."""
    if issuance >= TOTAL_SUPPLY:
        return 0.0
    halvings = math.floor(math.log2(1.0 / (1.0 - issuance / TOTAL_SUPPLY)))
    return DEFAULT_BLOCK_EMISSION / 2**halvings


def emits(s: Subnet) -> bool:
    """get_subnets_to_emit_to: started, subtoken enabled, registration allowed."""
    return s.first_emission is not None and s.subtoken_enabled and s.registration_allowed


def moving_price(s: Subnet) -> float:
    return s.moving_price if s.mechanism == 1 else 1.0


def root_proportion(snap: Snapshot, s: Subnet) -> float:
    """RootProp recomputed from live state, as the coinbase does."""
    weighted = snap.root_tao * snap.tao_weight
    total = weighted + s.alpha_issuance
    return weighted / total if total else 0.0


def root_share(snap: Snapshot, s: Subnet) -> float:
    """Root's cut of the subnet's α emission, paid off the top of the validator slot."""
    return min(DEFAULT_VALIDATOR_SHARE * root_proportion(snap, s), s.weights[3])


def root_sells(snap: Snapshot) -> bool:
    """get_network_root_sell_flag: root dividends are paid only if Σ EMA prices > 1, else recycled."""
    return sum(moving_price(s) for s in snap.subnets.values() if emits(s)) > 1.0


def _gate_pow(ratio: float, h: float) -> float:
    """safe_pow in I32F32: underflowing ln gives 0, overflowing exp saturates."""
    if ratio < I32F32_MIN_POSITIVE:
        return 0.0
    try:
        return min(ratio**h, I32F32_MAX)
    except OverflowError:
        return I32F32_MAX


def gate_bar(snap: Snapshot, shares: dict[int, float], block: int) -> float:
    """maybe_update_emission_gate_bar: theta is recomputed every 360 blocks, or if never set."""
    if snap.gate_bar > 0 and block % GATE_BAR_INTERVAL != 0:
        return snap.gate_bar
    positive = sorted((v for v in shares.values() if v > 0), reverse=True)
    if not positive:
        return snap.gate_bar
    if snap.bar_rank > 0:
        return positive[min(snap.bar_rank, len(positive)) - 1]
    cumulative = 0.0
    for share in positive:
        cumulative += share
        if cumulative >= snap.bar_quantile:
            return share
    return positive[-1]


def ungated_shares(snap: Snapshot) -> dict[int, float]:
    """EMA price share, scaled by (1 - MinerBurned) and renormalised (before the gate)."""
    nets = [s for s in snap.subnets.values() if emits(s)]
    total = sum(moving_price(s) for s in nets)
    price = {s.netuid: moving_price(s) / total if total else 0.0 for s in nets}

    weighted = {s.netuid: price[s.netuid] * (1 - min(s.miner_burned, 1.0)) for s in nets}
    total = sum(weighted.values())
    return {n: w / total for n, w in weighted.items()} if total > 0 else price


def shares(snap: Snapshot, block: int | None = None) -> dict[int, float]:
    """get_shares: the ungated shares passed through the emission gate."""
    block = snap.block + 1 if block is None else block
    out = ungated_shares(snap)
    theta = gate_bar(snap, out, block)
    if theta <= 0:
        return out
    h = snap.gate_exponent
    gated = {n: (v / (1 + _gate_pow(theta / v, h)) if v > 0 else v) for n, v in out.items()}
    total = sum(gated.values())
    return {n: v / total for n, v in gated.items()} if total > 0 else out


def subnet_emissions(snap: Snapshot, block: int | None = None) -> dict[int, float]:
    """get_subnet_block_emissions: τ per block to each subnet; disabled subnets' share moves to the rest."""
    block_emission = emission_for_issuance(snap.total_issuance)
    share = shares(snap, block)
    enabled = {n: v for n, v in share.items() if snap.subnets[n].emission_enabled}
    if len(enabled) < len(share):
        total = sum(enabled.values())
        share = {n: (enabled[n] / total if n in enabled and total > 0 else 0.0) for n in share}
    return {n: block_emission * v for n, v in share.items()}


@dataclass
class Terms:
    """get_subnet_terms for one subnet and one block."""
    tao_in: float       # τ injected into the pool
    alpha_in: float     # α injected into the pool alongside it
    alpha_out: float    # α emitted to participants
    excess_tao: float   # τ spent on a chain buy


def subnet_terms(snap: Snapshot, s: Subnet, tao_emission: float) -> Terms:
    """Inject at the pool price, capped at RootProp × α emission; the rest buys α."""
    alpha_out = emission_for_issuance(s.alpha_issuance)
    price = s.pool_price
    tao_in = tao_emission
    alpha_in = tao_emission / price if price else 0.0
    cap = root_proportion(snap, s) * alpha_out
    if alpha_in > cap:
        alpha_in = cap
        tao_in = alpha_in * price
    return Terms(tao_in, alpha_in, alpha_out, tao_emission - tao_in)
