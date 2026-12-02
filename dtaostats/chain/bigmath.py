"""Integer power adapted from safe-bigmath 0.4.2 (sam0x17, MIT), c37eadb7bfaf,
src/integer.rs:243-385,614-737."""

from math import gcd, isqrt
from functools import lru_cache

GUARD = 1 << 24


def _rounded(value):
    """integer.rs:731-737. Signed nearest, halves away from zero."""
    magnitude = (abs(value) + GUARD // 2) // GUARD
    return -magnitude if value < 0 else magnitude


def _ln1p(x, unit, iterations):
    """integer.rs:637-668. Every signed series division floors."""
    term = result = x
    shift = unit.bit_length() - 1
    previous = _rounded(result)
    for n in range(2, iterations + 1):
        term = (term * x) >> shift
        increment = term // n
        if increment == 0:
            break
        result += increment if n % 2 else -increment
        current = _rounded(result)
        if abs(increment) < GUARD or current == previous:
            break
        previous = current
    return result


@lru_cache(maxsize=16)
def _ln_two(unit, iterations):
    """integer.rs:693-729. This normalization constant depends only on precision and iteration limit."""
    return -_ln1p(-(unit >> 1), unit, iterations)


def _ln_integer(value, unit, ln_two, iterations):
    """integer.rs:693-729. Normalize the mantissa into [0.5, 1.5)."""
    shift = value.bit_length() - 1
    mantissa = (value * unit) >> shift
    if mantissa >= unit + (unit >> 1):
        mantissa >>= 1
        shift += 1
    return _ln1p(mantissa - unit, unit, iterations) + ln_two * shift


def _exp(x, unit, iterations):
    """integer.rs:670-691. Include the last term before testing convergence."""
    result = term = unit
    previous = _rounded(result)
    for n in range(1, iterations + 1):
        term = term * x // (unit * n)
        if term == 0:
            break
        result += term
        current = _rounded(result)
        if abs(term) < GUARD or current == previous:
            break
        previous = current
    return result


def _nth_root(value, degree):
    """integer.rs:614-635. floor(root(floor(num/den))) has the identical integer cutoff."""
    if degree == 1:
        return value
    if degree == 2:
        return isqrt(value)
    lo, hi = 0, 1 << ((value.bit_length() + degree - 1) // degree)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if mid**degree <= value:
            lo = mid
        else:
            hi = mid - 1
    return lo


def pow_ratio_scaled(num, den, exponent_num, exponent_den, precision, scale, max_iters=None):
    """integer.rs:41-45,265-385. SafeInt::pow_ratio_scaled returns None on invalid operands."""
    if den == 0 or exponent_den == 0:
        return None
    if num == 0:
        return 0
    if min(num, den, exponent_num, exponent_den, scale) < 0:
        return None
    if exponent_num == 0:
        return scale
    divisor = gcd(exponent_num, exponent_den)
    p, q = exponent_num // divisor, exponent_den // divisor
    if max(p, q) <= 1024:
        return _nth_root(num**p * scale**q // den**p, q)
    bits = max(precision, 32, scale.bit_length() + 8)
    unit = 1 << (bits + 24)
    iterations = min(4096, bits + 24 + 128) if max_iters is None else max(1, max_iters)
    ln_two = _ln_two(unit, iterations)
    log_num = _ln_integer(num, unit, ln_two, iterations)
    log_den = _ln_integer(den, unit, ln_two, iterations)
    value = _exp((log_num - log_den) * p // q, unit, iterations)
    return (_rounded(value) * scale) >> bits
