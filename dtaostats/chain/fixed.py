"""Raw-bit arithmetic for the formats used by the v497 price and coinbase hooks.

Transcendentals adapted to Python from substrate-fixed's transcendental.rs,
Copyright (c) 2019 Alain Brenzikofer, Apache-2.0.
"""

Q32 = 1 << 32
Q64 = 1 << 64
U64_MAX = Q64 - 1
U128_MAX = (1 << 128) - 1
I64_MAX = (1 << 63) - 1
I128_MAX = (1 << 127) - 1

# substrate-fixed src/consts.rs:122,130 and src/transcendental.rs:41-44.
# First narrow to I9F23, then widen to F32; the discarded bits stay discarded.
LOG2_E = (0xB8AA3B295C17F0BBBE87FED0691D3E88 >> 104) << 9
E = (0xADF85458A2BB4A9AAFDC5620273D3CF1 >> 103) << 9


def umul(a: int, b: int, frac: int) -> int:
    """U128 saturating product, substrate-fixed src/arith.rs:596-615."""
    return min((a * b) >> frac, U128_MAX)


def udiv(a: int, b: int, frac: int) -> int:
    """Checked fixed division or zero, primitives/safe-math/src/lib.rs:218-224."""
    if b == 0:
        return 0
    result = (a << frac) // b
    return result if result <= U128_MAX else 0


def q64_from_f32(bits: int) -> int:
    """Saturating cross-format cast, staking/stake_utils.rs:40-50,72."""
    return min(U128_MAX, max(bits, 0) << 32)


def whole_rao(bits: int) -> int:
    """U96F32 saturating_to_num::<u64>(), coinbase/run_coinbase.rs:17-20."""
    return min(U64_MAX, bits >> 32)


def log2(bits: int, maximum: int = I64_MAX) -> int | None:
    """Signed F32 -> signed F32; None is Err. substrate-fixed transcendental.rs:120-128,169-217."""
    if bits <= 0:
        return None
    negative = bits < Q32
    x = (Q32 * Q32) // bits if negative else bits
    if x > maximum:
        return None
    result = 0
    while x >= 2 * Q32:
        result += 1
        x = (x >> 1) + (x & 1)
    if x == Q32:
        result <<= 32
    else:
        for _ in range(32):
            x = (x * x) >> 32
            result <<= 1
            if x >= 2 * Q32:
                result |= 1
                x = (x >> 1) + (x & 1)
    return -result if negative else result


def ln(bits: int, maximum: int = I64_MAX) -> int | None:
    """substrate-fixed transcendental.rs:219-227, arith.rs:476-488 (divide toward zero)."""
    value = log2(bits, maximum)
    if value is None:
        return None
    magnitude = (abs(value) << 32) // LOG2_E
    return -magnitude if value < 0 else magnitude


def exp(bits: int, maximum: int = I64_MAX) -> int | None:
    """substrate-fixed transcendental.rs:229-281. The product is checked before division by i."""
    if bits == 0:
        return Q32
    if bits == Q32:
        return E
    operand = abs(bits)
    result = operand + Q32
    if result > maximum:  # Includes checked_neg(MIN).
        return None
    term = operand
    for i in range(2, 32):
        term = (term * operand) >> 32
        if term > maximum:
            return None
        term //= i
        result += term
        if result > maximum:
            return None
    return (Q32 * Q32) // result if bits < 0 else result


def pow_fixed(base: int, exponent: int, maximum: int = I64_MAX) -> int | None:
    """substrate-fixed transcendental.rs:283-316, same-format signed F32 specialization."""
    if base == 0:
        return 0
    if exponent == 0:
        return Q32
    if exponent == Q32:
        return base
    logarithm = ln(base, maximum)
    if logarithm is None:
        return None
    product = (logarithm * exponent) >> 32
    if not -maximum - 1 <= product <= maximum:
        return None
    return exp(product, maximum)
