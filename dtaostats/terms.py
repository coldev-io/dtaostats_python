"""get_subnet_terms: per-subnet tao_in / alpha_in / alpha_out / excess (U96F32), the pre-swap
emission terms the coinbase injects. frac=32 (U96F32)."""
from __future__ import annotations
FRAC = 32
U64_MAX = (1 << 64) - 1


def _sdiv(a, b):
    return (a << FRAC) // b if b else 0


def _smul(a, b):
    return (a * b) >> FRAC


def normalize_tao_weight(tao_weight_u64: int) -> int:
    return _sdiv(tao_weight_u64 << FRAC, U64_MAX << FRAC) if False else (tao_weight_u64 << FRAC) // U64_MAX


def root_proportion(root_tao_rao: int, tao_weight_u64: int, alpha_issuance_rao: int) -> int:
    tw = (tao_weight_u64 << FRAC) // U64_MAX       # U96F32 bits of TaoWeight/u64::MAX
    root_tao = root_tao_rao << FRAC
    alpha_iss = alpha_issuance_rao << FRAC
    weighted = _smul(root_tao, tw)
    denom = weighted + alpha_iss
    return _sdiv(weighted, denom) if denom else 0


def subnet_terms(tao_emission_u96: int, alpha_out_rao: int, price_u64f64: int,
                 root_tao_rao: int, tao_weight_u64: int, alpha_issuance_rao: int):
    alpha_emission = alpha_out_rao << FRAC
    price = price_u64f64 >> 32                      # U64F64 -> U96F32
    tao_in = tao_emission_u96
    alpha_in = _sdiv(tao_in, price) if price else 0
    rp = root_proportion(root_tao_rao, tao_weight_u64, alpha_issuance_rao)
    cap = _smul(rp, alpha_emission)
    if alpha_in > cap:
        alpha_in = cap
        tao_in = _smul(alpha_in, price)
    excess = tao_emission_u96 - tao_in
    if excess < 0:
        excess = 0
    return {
        "tao_in_rao": tao_in >> FRAC,
        "alpha_in_rao": alpha_in >> FRAC,
        "alpha_out_rao": alpha_emission >> FRAC,
        "excess_rao": excess >> FRAC,
        "capped": alpha_in == cap and cap < (tao_emission_u96 // (price or 1) if price else 0),
    }
