"""Integer-exact port of substrate-fixed transcendental ln/exp in I32F32 (frac=32, i64 bits),
and pallet_subtensor::subnet_emissions::safe_pow (the emission gate's power function)."""
from __future__ import annotations

FRAC = 32
ONE = 1 << FRAC
I64_MAX = (1 << 63) - 1
I64_MIN = -(1 << 63)
I32_MAX = (1 << 31) - 1
LOG2E_I32F32 = 6196327936          # consts::LOG2_E (U1F127) >> 104, then I9F23 -> I32F32 (<<9)
E_I32F32 = 11674931200            # consts::E (U2F126) >> 103, then I9F23 -> I32F32 (<<9)


def _log2_inner(x: int) -> int:
    one, two, result = ONE, 2 << FRAC, 0
    while x >= two:
        result += 1
        x >>= 1
    if x == one:
        return result << FRAC
    for _ in range(FRAC):
        x = (x * x) >> FRAC
        result <<= 1
        if x >= two:
            result |= 1
            x >>= 1
    return result


def log2(x: int):
    if x <= 0:
        return None
    if x < ONE:
        inv = (ONE << FRAC) // x           # D::from_num(1).checked_div(operand)
        return -_log2_inner(inv)
    return _log2_inner(x)


def ln(x: int):
    l = log2(x)
    if l is None:
        return None
    num = l << FRAC                        # I32F32 div, truncate toward zero
    q = abs(num) // LOG2E_I32F32
    return -q if num < 0 else q


def _ckmul(a: int, b: int):
    # substrate-fixed FixedI64 mul: (a*b) as i128 then arithmetic >> frac (floor toward -inf).
    r = (a * b) >> FRAC
    if r > I64_MAX or r < I64_MIN:
        return None
    return r


def _ckdiv_int(a: int, i: int):
    # a.checked_div(D::from_num(i)) == a // i in bits, toward zero
    q = abs(a) // i
    r = -q if a < 0 else q
    if r > I64_MAX or r < I64_MIN:
        return None
    return r


def _ckadd(a: int, b: int):
    r = a + b
    if r > I64_MAX or r < I64_MIN:
        return None
    return r


def exp(operand: int):
    if operand == 0:
        return ONE
    if operand == ONE:
        return E_I32F32
    neg = operand < 0
    if neg:
        operand = -operand
    result = _ckadd(operand, ONE)
    if result is None:
        return None
    term = operand
    for i in range(2, FRAC):
        term = _ckmul(term, operand)
        if term is None:
            return None
        term = _ckdiv_int(term, i)
        if term is None:
            return None
        result = _ckadd(result, term)
        if result is None:
            return None
    if neg:
        if result == 0:
            return None
        result = (ONE << FRAC) // result
    return result


def _sat_from_u64f64_to_i32f32(bits_u64f64: int) -> int:
    # U64F64 -> I32F32: truncate extra frac (>>32); saturate to i64 range.
    v = bits_u64f64 >> 32
    return min(v, I64_MAX)


def safe_pow(val_u64f64: int, p_u64f64: int) -> int:
    """pallet safe_pow(val, p) -> U64F64 bits. val,p are U64F64 bits."""
    val_i = _sat_from_u64f64_to_i32f32(val_u64f64)
    vln = ln(val_i)
    if vln is None:
        return 0
    p_i = min(p_u64f64 >> 32, I64_MAX)
    prod = _ckmul(p_i, vln)
    if prod is None:
        prod = I64_MAX if (p_i > 0) == (vln > 0) else I64_MIN
    e = exp(prod)
    if e is None:
        e = I32_MAX << FRAC                 # i32f32_max
    if e < 0:
        return 0
    return e << 32                           # I32F32 -> U64F64 (more frac bits, exact)
