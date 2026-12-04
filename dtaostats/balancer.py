"""Integer-exact port of pallet_subtensor_swap::balancer price math (the parts the coinbase and
spot price need). Weights are Perquintill (u64 parts of 1e18); prices/reserves are U64F64 bits."""
from __future__ import annotations

PERQUINTILL = 1_000_000_000_000_000_000          # Perquintill ACCURACY (1.0)
MIN_WEIGHT = PERQUINTILL // 100                   # 0.01
FRAC = 64                                         # U64F64


def _u64f64_from_int(n: int) -> int:
    return n << FRAC


def _safe_div(a: int, b: int) -> int:
    # U64F64 checked_div truncating; 0 on divide-by-zero (safe_div semantics).
    if b == 0:
        return 0
    return (a << FRAC) // b


def _sat_mul(a: int, b: int) -> int:
    return (a * b) >> FRAC


def calculate_price(quote_weight: int, alpha_reserve: int, tao_reserve: int) -> int:
    """Balancer::calculate_price(x=alpha, y=tao) = (w1/w2) * (y/x), U64F64 bits.
    quote_weight = w2 in Perquintill parts; w1 = 1e18 - w2."""
    w2 = quote_weight
    w1 = PERQUINTILL - w2
    w2f = _u64f64_from_int(w2)
    w1f = _u64f64_from_int(w1)
    xf = _u64f64_from_int(alpha_reserve)
    yf = _u64f64_from_int(tao_reserve)
    r1 = _safe_div(w1f, w2f)      # w1/w2
    r2 = _safe_div(yf, xf)        # y/x
    return _sat_mul(r1, r2)


def current_alpha_price(mechanism: int, quote_weight: int, alpha_reserve: int, tao_reserve: int) -> int:
    """Pallet::current_price. Dynamic (mech 1): price from reserves+weight; else 1.0 (U64F64 bits)."""
    if mechanism == 1:
        if alpha_reserve != 0:
            return calculate_price(quote_weight, alpha_reserve, tao_reserve)
        return 0
    return _u64f64_from_int(1)
