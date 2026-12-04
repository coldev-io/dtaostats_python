"""Exact U64F64 port of the TAO-emission share pipeline:
get_shares (price-EMA shares -> (1-MinerBurned) reweight -> emission gate) and
get_subnet_block_emissions (disabled-subnet redistribution -> per-subnet TAO emission)."""
from __future__ import annotations
from .transcendental import safe_pow

FRAC = 64
ONE = 1 << FRAC


def _safe_div(a: int, b: int) -> int:
    return (a << FRAC) // b if b else 0


def _sat_mul(a: int, b: int) -> int:
    return (a * b) >> FRAC


def price_ema_shares(moving_prices: dict) -> dict:
    total = 0
    for mp in moving_prices.values():
        total += mp
    return {nu: (_safe_div(mp, total) if total else 0) for nu, mp in moving_prices.items()}


def scale_by_miner_burn(shares: dict, miner_burned: dict) -> dict:
    weighted = {}
    for nu, share in shares.items():
        burned = min(miner_burned.get(nu, 0), ONE)
        factor = ONE - burned
        weighted[nu] = _sat_mul(share, factor)
    total = sum(weighted.values())
    if total > 0:
        return {nu: _safe_div(w, total) for nu, w in weighted.items()}
    return dict(shares)


def apply_gate(shares: dict, theta: int, h: int) -> dict:
    if theta <= 0:
        return shares
    ungated = dict(shares)
    out = {}
    for nu, share in shares.items():
        if share <= 0:
            out[nu] = share
            continue
        ratio = _safe_div(theta, share)
        gate = _safe_div(ONE, ONE + safe_pow(ratio, h))
        out[nu] = _sat_mul(share, gate)
    total = sum(out.values())
    if total > 0:
        return {nu: _safe_div(v, total) for nu, v in out.items()}
    return ungated


def recompute_bar(shares: dict, rank: int) -> int:
    """maybe_update_emission_gate_bar rank-mode: theta = rank-th largest positive share."""
    pos = sorted([s for s in shares.values() if s > 0], reverse=True)
    if not pos:
        return 0
    idx = rank - 1
    if idx < len(pos):
        return pos[idx]
    return pos[-1]


def get_shares(moving_prices: dict, miner_burned: dict, theta: int, h: int,
               block: int, rank: int, bar_interval: int = 360) -> dict:
    shares = price_ema_shares(moving_prices)
    shares = scale_by_miner_burn(shares, miner_burned)
    if block % bar_interval == 0 or theta <= 0:
        theta = recompute_bar(shares, rank)
    shares = apply_gate(shares, theta, h)
    return shares


def subnet_block_emissions(shares: dict, enabled: dict, block_emission_tao: int) -> dict:
    """-> U96F32 bits of each subnet's TAO emission this block."""
    has_disabled = any(not enabled.get(nu, True) for nu in shares)
    enabled_sum = sum(s for nu, s in shares.items() if enabled.get(nu, True))
    out = {}
    be_u64f64 = block_emission_tao << FRAC
    for nu, share in shares.items():
        if has_disabled:
            s = (_safe_div(share, enabled_sum) if (enabled.get(nu, True) and enabled_sum > 0) else 0)
        else:
            s = share
        emission_u64f64 = _sat_mul(be_u64f64, s)
        out[nu] = emission_u64f64 >> 32          # U96F32::saturating_from_num(U64F64)
    return out
