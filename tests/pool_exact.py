"""Reference port of subtensor spec-498 balancer pool math (pallets/swap) for verification.

All U64F64 values are carried as Python ints holding the raw 128-bit "bits" (value * 2^64).
"""
from math import gcd

U64_MAX = (1 << 64) - 1
U128_MAX = (1 << 128) - 1
ONE_FX = 1 << 64            # U64F64 1.0
ACC = 10**18                # Perquintill ACCURACY
MIN_WEIGHT = ACC // 100     # 0.01


# ---------------- substrate-fixed U64F64 ----------------
def fx_int(n):
    """U64F64::saturating_from_num(<u64|u16>)  (exact for n <= u64::MAX)."""
    assert 0 <= n <= U64_MAX
    return n << 64


def fx_div(a, b):
    """safe_div == checked_div().unwrap_or_default(): 0 on b==0 or overflow; else floor."""
    if b == 0:
        return 0
    q = (a << 64) // b
    return q if q <= U128_MAX else 0


def fx_mul(a, b):
    """saturating_mul: floor(a*b / 2^64), saturate to max."""
    p = (a * b) >> 64
    return p if p <= U128_MAX else U128_MAX


def fx_sub(a, b):
    return a - b if a > b else 0


def fx_to_u64(a):
    """saturating_to_num::<u64>() : floor; U64F64 int part always fits u64."""
    return min(a >> 64, U64_MAX)


def fx_from_f64(x):
    """U64F64::from_num(f64): round to nearest, ties to even (only used for test vectors)."""
    from fractions import Fraction
    v = Fraction(x) * (1 << 64)
    fl = v.numerator // v.denominator
    rem = v - fl
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and fl % 2 == 1):
        fl += 1
    return fl


# ---------------- sp-arithmetic Perquintill ----------------
def perq_from_rational(p, q):
    """Perquintill::from_rational(p, q): Rounding::Down; q==0 or p>q -> one()."""
    if q == 0 or p > q:
        return ACC
    return (ACC * p) // q


# ---------------- safe-bigmath SafeInt::pow_ratio_scaled ----------------
def _trunc_divrem(a, b):  # num_bigint div_rem: truncate toward zero, rem has sign of a
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def round_to_precision(value, g):
    t, r = _trunc_divrem(value, g)
    if r != 0 and (abs(r) << 1) >= abs(g):
        t += 1 if r > 0 else -1
    return t


def ln1p_fixed(x, scale, g, max_iters):
    term = x
    result = term
    prev = round_to_precision(result, g)
    for n in range(2, max_iters + 1):
        term = (term * x) // scale          # div_floor
        if term == 0:
            break
        nxt = term // n                     # div_floor
        if nxt == 0:
            break
        if n % 2 == 0:
            result -= nxt
        else:
            result += nxt
        rounded = round_to_precision(result, g)
        if abs(nxt) < abs(g) or rounded == prev:
            break
        prev = rounded
    return result


def exp_fixed(x, scale, g, max_iters):
    term = scale
    result = term
    prev = round_to_precision(result, g)
    for n in range(1, max_iters + 1):
        term = (term * x) // (scale * n)    # div_floor
        if term == 0:
            break
        result += term
        rounded = round_to_precision(result, g)
        if abs(term) < abs(g) or rounded == prev:
            break
        prev = rounded
    return result


def ln_biguint(value, internal_precision, internal_scale, g, ln_two, max_iters):
    if value == 0:
        return 0
    shift = max(value.bit_length() - 1, 0)
    mantissa = (value << internal_precision) >> shift
    if mantissa >= internal_scale + (internal_scale >> 1):
        mantissa >>= 1
        shift += 1
    ln_m = ln1p_fixed(mantissa - internal_scale, internal_scale, g, max_iters)
    return ln_m + ln_two * shift


def nth_root_ratio_floor(num, den, q):
    if q == 0:
        return 0
    low, high = 0, 1
    while high ** q * den <= num:
        high <<= 1
    while low < high:
        mid = (low + high + 1) >> 1
        if mid ** q * den <= num:
            low = mid
        else:
            high = mid - 1
    return low


_LN2_CACHE = {}


def pow_ratio_scaled(bn, bd, en, ed, precision, scale, max_iters=None, force_fallback=False):
    if bd == 0 or ed == 0:
        return None
    if bn == 0:
        return 0
    if scale < 0 or bn < 0 or bd < 0:
        return None
    if en == 0:
        return scale
    g = gcd(en, ed)
    if g > 1:
        en //= g
        ed //= g
    scale_bits = scale.bit_length()
    if not force_fallback and en.bit_length() <= 32 and ed.bit_length() <= 32:
        if en <= 1024 and ed <= 1024:
            return nth_root_ratio_floor(bn ** en * scale ** ed, bd ** en, ed)
    requested_precision = max(precision, 32, scale_bits + 8)
    guard_bits = 24
    internal_precision = requested_precision + guard_bits
    default_max_iters = min(4096, internal_precision + 128)
    mi = max(max_iters if max_iters is not None else default_max_iters, 1)
    target_scale = 1 << requested_precision
    gf = 1 << guard_bits
    internal_scale = target_scale << guard_bits
    key = (internal_precision, mi)
    if key not in _LN2_CACHE:
        _LN2_CACHE[key] = -ln1p_fixed(-(internal_scale >> 1), internal_scale, gf, mi)
    ln_two = _LN2_CACHE[key]
    ln_num = ln_biguint(bn, internal_precision, internal_scale, gf, ln_two, mi)
    ln_den = ln_biguint(bd, internal_precision, internal_scale, gf, ln_two, mi)
    ln_scaled = ((ln_num - ln_den) * en) // ed
    exp_fp = exp_fixed(ln_scaled, internal_scale, gf, mi)
    exp_req = round_to_precision(exp_fp, gf)
    return (exp_req * scale) // target_scale


# ---------------- Balancer (pallets/swap/src/pallet/balancer.rs) ----------------
def exp_scaled(quote, x, dx, base_quote):
    """balancer.rs:139. quote = Perquintill parts of quote (TAO) weight. Returns U64F64 bits."""
    xpdx = min(x + dx, U64_MAX) if dx >= 0 else max(x + dx, 0)
    if xpdx == 0:
        return 0
    w1 = ACC - quote
    w2 = quote
    if base_quote:
        r = pow_ratio_scaled(x, xpdx, w1, w2, 256, ACC)
    else:
        r = pow_ratio_scaled(x, xpdx, w2, w1, 256, ACC)
    if r is not None and 0 <= r <= U64_MAX:
        res = fx_div(fx_int(r), fx_int(ACC))
        return min(res, ONE_FX) if dx >= 0 else res
    return 0


def calculate_price(quote, x_alpha, y_tao):
    """balancer.rs:220 -> U64F64 bits of (w1/w2)*(y/x)."""
    w2 = fx_int(quote)
    w1 = fx_int(ACC - quote)
    return fx_mul(fx_div(w1, w2), fx_div(fx_int(y_tao), fx_int(x_alpha)))


def mul_perquintill_round(parts, value):
    return min((value * parts + ACC // 2) // ACC, U128_MAX)


def update_weights_for_added_liquidity(quote, tao_res, alpha_res, tao_d, alpha_d):
    """balancer.rs:259. Returns new quote parts, or None on BalancerError::InvalidValue."""
    T2 = tao_res + tao_d
    A2 = alpha_res + alpha_d
    q1 = mul_perquintill_round(ACC - quote, min(tao_res * A2, U128_MAX))
    q2 = mul_perquintill_round(quote, min(alpha_res * T2, U128_MAX))
    qs = min(q1 + q2, U128_MAX)
    new_q = perq_from_rational(q2, qs) if qs != 0 else perq_from_rational(1, 2)
    if (ACC - new_q) >= MIN_WEIGHT and new_q >= MIN_WEIGHT:
        return new_q
    return None


def _delta_in_common(r, reserve):
    if r is None:
        return 0
    if 0 <= r <= U64_MAX:
        e = fx_int(r)
    elif r > U64_MAX:
        e = fx_int(U64_MAX)
    else:
        e = 0
    m = fx_sub(fx_div(e, fx_int(ACC)), ONE_FX)
    return fx_to_u64(fx_mul(fx_int(reserve), m))


def calculate_quote_delta_in(quote, cur_bits, tgt_bits, tao_reserve):
    """balancer.rs:303  dy = y*((p'/p)^w1 - 1)"""
    r = pow_ratio_scaled(tgt_bits, cur_bits, ACC - quote, ACC, 1024, ACC)
    return _delta_in_common(r, tao_reserve)


def calculate_base_delta_in(quote, cur_bits, tgt_bits, alpha_reserve):
    """balancer.rs:348  dx = x*((p/p')^w2 - 1)"""
    r = pow_ratio_scaled(cur_bits, tgt_bits, quote, ACC, 1024, ACC)
    return _delta_in_common(r, alpha_reserve)


# ---------------- swap_step.rs conversions ----------------
def buy_out(quote, tao_res, alpha_res, tao_in):
    """swap_step.rs:214 convert_deltas TAO->alpha."""
    e = exp_scaled(quote, tao_res, tao_in, base_quote=False)
    return fx_to_u64(fx_mul(fx_int(alpha_res), fx_sub(ONE_FX, e)))


def sell_out(quote, tao_res, alpha_res, alpha_in):
    """swap_step.rs:258 convert_deltas alpha->TAO."""
    e = exp_scaled(quote, alpha_res, alpha_in, base_quote=True)
    return fx_to_u64(fx_mul(fx_int(tao_res), fx_sub(ONE_FX, e)))


# ---------------- impls.rs adjust_protocol_liquidity ----------------
def adjust_protocol_liquidity(st, tao_delta, alpha_delta):
    """impls.rs:99. st: dict with keys quote, tao_res, alpha_res, tao_reservoir, alpha_reservoir.
    Mutates st's quote/reservoirs (NOT the reserves) and returns (active_tao, active_alpha)."""
    pend_t = min(st['tao_reservoir'] + tao_delta, U64_MAX)
    pend_a = min(st['alpha_reservoir'] + alpha_delta, U64_MAX)
    for (dt, da) in ((pend_t, pend_a), (0, pend_a), (pend_t, 0)):
        nq = update_weights_for_added_liquidity(st['quote'], st['tao_res'], st['alpha_res'], dt, da)
        if nq is not None:
            st['quote'] = nq
            st['tao_reservoir'] = pend_t - dt
            st['alpha_reservoir'] = pend_a - da
            return dt, da
    st['tao_reservoir'] = pend_t
    st['alpha_reservoir'] = pend_a
    return 0, 0


# ---------------- impls.rs / swap_step.rs engine + stake_utils.rs bookkeeping ----------------
MIN_RESERVE = 1_000_000            # runtime SwapMinimumReserve
MAX_IN_MULT = 1_000                # swap_step.rs MAX_SWAP_INPUT_RESERVE_MULTIPLIER
MIN_PRICE_RAO = 1_000              # impls.rs min_price_inner
MAX_PRICE_RAO = 10**18             # impls.rs max_price_inner


class SwapError(Exception):
    pass


def limit_to_fx(price_limit_rao):
    """impls.rs:467  U64F64(price_limit) / U64F64(1e9)."""
    return fx_div(fx_int(price_limit_rao), fx_int(1_000_000_000))


def current_price(p):
    """impls.rs:22  (p: pool dict with mechanism, quote, tao, alpha)."""
    if p['mechanism'] != 1:
        return ONE_FX
    if p['alpha'] == 0:
        return 0
    return calculate_price(p['quote'], p['alpha'], p['tao'])


def fee_amount(p, amount, drop_fees):
    """impls.rs:371"""
    if drop_fees or p['mechanism'] != 1:
        return 0
    rate = fx_div(fx_int(p['fee_rate']), fx_int(65535))
    return fx_to_u64(fx_mul(fx_int(amount), rate))


def do_swap(p, is_buy, amount, price_limit_rao, drop_fees):
    """Non-simulated SwapEngine::swap for mechanism 1 (impls.rs:245-366, swap_step.rs).
    Returns (paid_in, paid_out, fee_paid, fee_to_author). Does NOT touch p['tao']/p['alpha']
    (the subtensor caller does). May set p['initialized'] / p['quote'] (pool init)."""
    limit = limit_to_fx(price_limit_rao)
    fee0 = fee_amount(p, amount, drop_fees)
    reserve_in = p['tao'] if is_buy else p['alpha']
    reserve_out = p['alpha'] if is_buy else p['tao']
    if amount - fee0 > min(reserve_in * MAX_IN_MULT, U64_MAX):
        raise SwapError('SwapInputTooLarge')
    if reserve_out < MIN_RESERVE:
        raise SwapError('ReservesTooLow')
    if not p['initialized']:                       # maybe_initialize_palswap(netuid, None)
        p['quote'] = ACC // 2
        p['initialized'] = True                    # (rolled back if this swap errors)
    cur = current_price(p)
    if not (cur < limit if is_buy else cur > limit):
        raise SwapError('PriceLimitExceeded')
    q, T, A = p['quote'], p['tao'], p['alpha']
    req_in = amount - fee0
    if is_buy:
        req_out = buy_out(q, T, A, req_in)
        target = calculate_price(q, max(A - req_out, 0), min(T + req_in, U64_MAX))
        closer = target <= limit
    else:
        req_out = sell_out(q, T, A, req_in)
        target = calculate_price(q, min(A + req_in, U64_MAX), max(T - req_out, 0))
        closer = target >= limit
    fee = fee0
    if closer:
        d_in = req_in
    else:
        d_in = (calculate_quote_delta_in(q, cur, limit, T) if is_buy
                else calculate_base_delta_in(q, cur, limit, A))
        rate = 0 if drop_fees else fx_int(p['fee_rate'])
        fee = fx_to_u64(fx_mul(fx_int(d_in), fx_div(rate, fx_sub(fx_int(65535), rate))))
    if d_in == req_in:
        d_out = req_out
    else:
        d_out = buy_out(q, T, A, d_in) if is_buy else sell_out(q, T, A, d_in)
    to_author = 0
    if d_in != 0:
        if d_out == 0:
            raise SwapError('ReservesTooLow')
        to_author = fee
    if reserve_out < d_out:
        raise SwapError('InsufficientLiquidity')   # committed error in the chain; caller sees Err
    return d_in, d_out, fee, to_author


def swap_tao_for_alpha(p, tao, price_limit_rao, drop_fees):
    """stake_utils.rs:988-1039 (mechanism 1). Mutates pool + subtensor aggregates in p."""
    paid_in, paid_out, fee, to_author = do_swap(p, True, tao, price_limit_rao, drop_fees)
    p['alpha'] = max(p['alpha'] - paid_out, 0)              # decrease_provided_alpha_reserve
    p['alpha_out'] = min(p['alpha_out'] + paid_out, U64_MAX)
    p['tao'] = min(p['tao'] + paid_in, U64_MAX)
    p['total_stake'] = min(p['total_stake'] + paid_in, U64_MAX)
    p['volume'] += tao
    return paid_in, paid_out, fee, to_author


def swap_alpha_for_tao(p, alpha, price_limit_rao, drop_fees):
    """stake_utils.rs:1044-1093 (mechanism 1)."""
    paid_in, paid_out, fee, to_author = do_swap(p, False, alpha, price_limit_rao, drop_fees)
    p['alpha'] = min(p['alpha'] + paid_in, U64_MAX)
    p['alpha_out'] = max(p['alpha_out'] - paid_in, 0)
    p['tao'] = max(p['tao'] - paid_out, 0)                   # decrease_provided_tao_reserve
    p['total_stake'] = max(p['total_stake'] - paid_out, 0)
    p['volume'] += paid_out
    return paid_in, paid_out, fee, to_author
