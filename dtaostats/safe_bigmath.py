"""Faithful port of sam0x17/safe-bigmath pow_ratio_scaled (rev c37eadb), the big-integer power the
balancer swap uses. Only the positive-base path is needed. BigInt is Python int; div_floor is //,
div_rem is toward zero (Rust num-bigint semantics)."""
from __future__ import annotations
from math import gcd

DEFAULT_MAX_ITERS = 4096
MAX_EXACT_EXPONENT = 1024


def _div_rem_tz(a: int, b: int):
    q = abs(a) // abs(b)
    if (a < 0) ^ (b < 0):
        q = -q
    return q, a - q * b


def round_to_precision(value: int, guard_factor: int) -> int:
    truncated, remainder = _div_rem_tz(value, guard_factor)
    if remainder != 0 and (abs(remainder) << 1) >= abs(guard_factor):
        truncated += (1 if remainder > 0 else -1)
    return truncated


def ln1p_fixed(x_fp: int, scale: int, guard_factor: int, max_iters: int) -> int:
    term = x_fp
    result = x_fp
    prev = round_to_precision(result, guard_factor)
    for n in range(2, max_iters + 1):
        term = (term * x_fp) // scale
        if term == 0:
            break
        nxt = term // n
        if nxt == 0:
            break
        if n % 2 == 0:
            result -= nxt
        else:
            result += nxt
        rounded = round_to_precision(result, guard_factor)
        if abs(nxt) < abs(guard_factor) or rounded == prev:
            break
        prev = rounded
    return result


def exp_fixed(x_fp: int, scale: int, guard_factor: int, max_iters: int) -> int:
    term = scale
    result = scale
    prev = round_to_precision(result, guard_factor)
    for n in range(1, max_iters + 1):
        term = (term * x_fp) // (scale * n)
        if term == 0:
            break
        result += term
        rounded = round_to_precision(result, guard_factor)
        if abs(term) < abs(guard_factor) or rounded == prev:
            break
        prev = rounded
    return result


def ln_biguint(value: int, internal_precision: int, internal_scale_uint: int,
               internal_scale: int, guard_factor: int, ln_two: int, max_iters: int) -> int:
    if value == 0:
        return 0
    int_prec = internal_precision
    shift = value.bit_length() - 1
    mantissa = (value << int_prec) >> shift
    half_scale = internal_scale_uint >> 1
    if mantissa >= internal_scale_uint + half_scale:
        mantissa >>= 1
        shift += 1
    ln_mantissa = ln1p_fixed(mantissa - internal_scale, internal_scale, guard_factor, max_iters)
    return ln_mantissa + ln_two * shift


def _nth_root_ratio_floor(target_num: int, target_den: int, q: int) -> int:
    if q == 0:
        return 0
    low, high = 0, 1
    while (high ** q) * target_den <= target_num:
        high <<= 1
    while low < high:
        mid = (low + high + 1) >> 1
        if (mid ** q) * target_den <= target_num:
            low = mid
        else:
            high = mid - 1
    return low


def pow_ratio_scaled(base_num: int, base_den: int, exp_num: int, exp_den: int,
                     precision: int, scale: int):
    if base_den == 0 or exp_den == 0 or base_num < 0 or base_den < 0 or scale < 0:
        return None
    if base_num == 0:
        return 0
    if exp_num == 0:
        return scale
    g = gcd(exp_num, exp_den)
    if g > 1:
        exp_num //= g
        exp_den //= g
    scale_bits = scale.bit_length()
    if exp_num.bit_length() <= 32 and exp_den.bit_length() <= 32:
        if exp_num <= MAX_EXACT_EXPONENT and exp_den <= MAX_EXACT_EXPONENT:
            target_num = (base_num ** exp_num) * (scale ** exp_den)
            target_den = base_den ** exp_num
            return _nth_root_ratio_floor(target_num, target_den, exp_den)
    requested_precision = max(precision, 32, scale_bits + 8)
    guard_bits = 24
    internal_precision = requested_precision + guard_bits
    max_iters = min(DEFAULT_MAX_ITERS, internal_precision + 128)
    target_scale = 1 << requested_precision
    guard_factor = 1 << guard_bits
    internal_scale = target_scale << guard_bits
    internal_scale_uint = internal_scale
    ln_half = ln1p_fixed(-(internal_scale >> 1), internal_scale, guard_factor, max_iters)
    ln_two = -ln_half
    ln_num = ln_biguint(base_num, internal_precision, internal_scale_uint, internal_scale,
                        guard_factor, ln_two, max_iters)
    ln_den = ln_biguint(base_den, internal_precision, internal_scale_uint, internal_scale,
                        guard_factor, ln_two, max_iters)
    ln_base = ln_num - ln_den
    ln_scaled = (ln_base * exp_num) // exp_den
    exp_fp = exp_fixed(ln_scaled, internal_scale, guard_factor, max_iters)
    exp_requested = round_to_precision(exp_fp, guard_factor)
    return (exp_requested * scale) // target_scale
