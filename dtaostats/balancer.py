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


# ---- liquidity injection: balancer weight update + adjust_protocol_liquidity ----

def mul_perquintill_round(p_parts: int, value: int) -> int:
    """Balancer::mul_perquintill_round: round(p_parts * value / ACCURACY) half-up (U256 math)."""
    num = value * p_parts
    den = PERQUINTILL
    return (num + den // 2) // den


def from_rational_down(a: int, b: int) -> int:
    """Perquintill::from_rational(a, b) == from_rational_with_rounding(.., Down): floor(a/b * ACCURACY)."""
    if b == 0:
        return PERQUINTILL // 2
    v = (a * PERQUINTILL) // b
    return min(v, PERQUINTILL)


def update_quote_weight(quote_weight, tao_reserve, alpha_reserve, tao_delta, alpha_delta):
    """Balancer::update_weights_for_added_liquidity -> new quote weight, or None if out of range."""
    new_tao = tao_reserve + tao_delta
    new_alpha = alpha_reserve + alpha_delta
    base = PERQUINTILL - quote_weight
    q1 = mul_perquintill_round(base, tao_reserve * new_alpha)
    q2 = mul_perquintill_round(quote_weight, alpha_reserve * new_tao)
    q_sum = q1 + q2
    new_quote = from_rational_down(q2, q_sum) if q_sum != 0 else PERQUINTILL // 2
    if (PERQUINTILL - new_quote) >= MIN_WEIGHT and new_quote >= MIN_WEIGHT:
        return new_quote
    return None


def adjust_protocol_liquidity(quote_weight, alpha_reserve, tao_reserve,
                              tao_reservoir, alpha_reservoir, tao_delta, alpha_delta):
    """Returns (price_active_tao, price_active_alpha, new_quote_weight, new_tao_reservoir,
    new_alpha_reservoir). Mirrors the 3-try fallback in swap::impls::adjust_protocol_liquidity."""
    pending_tao = tao_reservoir + tao_delta
    pending_alpha = alpha_reservoir + alpha_delta
    nq = update_quote_weight(quote_weight, tao_reserve, alpha_reserve, pending_tao, pending_alpha)
    if nq is not None:
        return (pending_tao, pending_alpha, nq, 0, 0)
    nq = update_quote_weight(quote_weight, tao_reserve, alpha_reserve, 0, pending_alpha)
    if nq is not None:
        return (0, pending_alpha, nq, pending_tao, 0)
    nq = update_quote_weight(quote_weight, tao_reserve, alpha_reserve, pending_tao, 0)
    if nq is not None:
        return (pending_tao, 0, nq, 0, pending_alpha)
    return (0, 0, quote_weight, pending_tao, pending_alpha)


# ---- buy swap (excess TAO -> protocol alpha), the capped-subnet chain-buy path ----
from .safe_bigmath import pow_ratio_scaled


def exp_quote_base(quote_weight: int, tao_reserve: int, dy: int) -> int:
    """Balancer::exp_quote_base = (y/(y+dy))^(w2/w1) as U64F64 bits, clamped to 1.0 (dy>=0)."""
    x_plus = tao_reserve + dy
    if x_plus == 0:
        return 0
    w1 = PERQUINTILL - quote_weight
    w2 = quote_weight
    r = pow_ratio_scaled(tao_reserve, x_plus, w2, w1, 256, PERQUINTILL)
    if r is None:
        return 0
    r_u64 = min(r, (1 << 64) - 1)
    e = (r_u64 << FRAC) // PERQUINTILL
    return min(e, 1 << FRAC)


def buy_alpha_for_tao(quote_weight: int, alpha_reserve: int, tao_reserve: int, tao_in: int) -> int:
    """swap_tao_for_alpha full-fill buy -> bought_alpha = alpha_reserve*(1 - exp_quote_base)."""
    e = exp_quote_base(quote_weight, tao_reserve, tao_in)
    return (alpha_reserve * ((1 << FRAC) - e)) >> FRAC
