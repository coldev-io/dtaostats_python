"""The runtime's number types, bit for bit, on Python integers.

Values are raw bits. Each fixed type is (total bits, fractional bits, signed), as in
substrate_fixed (encointer/substrate-fixed v0.6.0): multiplication floors (the wide
product is shifted right), division truncates toward zero, `saturating_*` clamps to the
type's range and `checked_*` returns None on overflow or division by zero. `safe_div`
(subtensor's safe-math) is `checked_div(..).unwrap_or_default()`, i.e. 0 on failure.

Also here: the transcendental functions the runtime calls (`log2`, `ln`, `exp` of
substrate_fixed), Perquintill arithmetic of sp-arithmetic, and `pow_ratio_scaled` of
safe-bigmath (sam0x17/safe-bigmath c37eadb), which the balancer swap uses.
"""
from __future__ import annotations

import math
from fractions import Fraction


class FT:
    __slots__ = ("bits", "frac", "signed", "min", "max", "one", "name")

    def __init__(self, name: str, bits: int, frac: int, signed: bool):
        self.name = name
        self.bits = bits
        self.frac = frac
        self.signed = signed
        if signed:
            self.min = -(1 << (bits - 1))
            self.max = (1 << (bits - 1)) - 1
        else:
            self.min = 0
            self.max = (1 << bits) - 1
        self.one = 1 << frac

    # -- construction / conversion ---------------------------------------------------
    def sat(self, raw: int) -> int:
        return self.min if raw < self.min else self.max if raw > self.max else raw

    def from_int(self, n: int) -> int:
        return self.sat(n << self.frac)

    def from_fixed(self, raw: int, src: "FT") -> int:
        """saturating_from_num(other fixed): fractional bits truncated toward -inf."""
        d = self.frac - src.frac
        v = raw << d if d >= 0 else raw >> (-d)
        return self.sat(v)

    def from_float(self, x: float) -> int:
        """saturating_from_num(f64): round to nearest, ties to even (fixed crate)."""
        q = Fraction(x) * self.one
        n = math.floor(q)
        r = q - n
        if r > Fraction(1, 2) or (r == Fraction(1, 2) and n % 2 == 1):
            n += 1
        return self.sat(n)

    def to_int(self, raw: int) -> int:
        """saturating_to_num::<u64>() for non-negative values: floor."""
        v = raw >> self.frac
        return max(0, min(v, (1 << 64) - 1))

    def to_float(self, raw: int) -> float:
        return raw / self.one

    # -- arithmetic --------------------------------------------------------------------
    def mul(self, a: int, b: int) -> int:  # saturating_mul
        return self.sat((a * b) >> self.frac)

    def checked_mul(self, a: int, b: int):
        v = (a * b) >> self.frac
        return v if self.min <= v <= self.max else None

    def checked_div(self, a: int, b: int):
        if b == 0:
            return None
        num = a << self.frac
        q = abs(num) // abs(b)
        if (num < 0) != (b < 0):
            q = -q
        return q if self.min <= q <= self.max else None

    def safe_div(self, a: int, b: int) -> int:
        v = self.checked_div(a, b)
        return 0 if v is None else v

    def add(self, a: int, b: int) -> int:
        return self.sat(a + b)

    def sub(self, a: int, b: int) -> int:
        return self.sat(a - b)


U64F64 = FT("U64F64", 128, 64, False)
U96F32 = FT("U96F32", 128, 32, False)
I96F32 = FT("I96F32", 128, 32, True)
I64F64 = FT("I64F64", 128, 64, True)
I32F32 = FT("I32F32", 64, 32, True)

# Constants of substrate_fixed::transcendental, stored as I9F23 (23 fractional bits):
# consts::LOG2_E (U1F127) >> 104 and consts::E (U2F126) >> 103.
LOG2_E_I9F23 = 0xB8AA_3B29_5C17_F0BB_BE87_FED0_691D_3E88 >> 104
E_I9F23 = 0xADF8_5458_A2BB_4A9A_AFDC_5620_273D_3CF1 >> 103


def _rs(x: int) -> int:
    return (x >> 1) + (x & 1)


def _log2_inner(x: int, t: FT) -> int:
    two = 2 << t.frac
    one = 1 << t.frac
    result = 0
    while x >= two:
        result += 1
        x = _rs(x)
    if x == one:
        return t.sat(result << t.frac)
    for _ in range(t.frac):
        x = t.sat((x * x) >> t.frac)
        result <<= 1
        if x >= two:
            result |= 1
            x = _rs(x)
    return result


def log2(x: int, t: FT):
    """substrate_fixed::transcendental::log2 (S = D = t); None for x <= 0."""
    if x <= 0:
        return None
    one = 1 << t.frac
    if x < one:
        inv = t.checked_div(one, x)
        if inv is None:
            return None
        return -_log2_inner(inv, t)
    return _log2_inner(x, t)


def ln(x: int, t: FT):
    l2 = log2(x, t)
    if l2 is None:
        return None
    return t.checked_div(l2, LOG2_E_I9F23 << (t.frac - 23))


def exp(x: int, t: FT):
    """substrate_fixed::transcendental::exp (S = D = t); None on overflow."""
    one = 1 << t.frac
    if x == 0:
        return one
    if x == one:
        return E_I9F23 << (t.frac - 23)
    neg = x < 0
    if neg:
        x = -x
    result = x + one
    if result > t.max:
        return None
    term = x
    for i in range(2, t.frac):
        term = t.checked_mul(term, x)
        if term is None:
            return None
        term = t.checked_div(term, i << t.frac)
        if term is None:
            return None
        result = result + term
        if result > t.max:
            return None
    if neg:
        return t.checked_div(one, result)
    return result


def safe_pow(val_u64f64: int, p_u64f64: int) -> int:
    """subtensor's safe_pow(U64F64, U64F64) -> U64F64 via I32F32 ln/exp."""
    i32max = I32F32.from_int((1 << 31) - 1)
    v = ln(I32F32.from_fixed(val_u64f64, U64F64), I32F32)
    if v is None:
        return 0
    arg = I32F32.mul(I32F32.from_fixed(p_u64f64, U64F64), v)
    e = exp(arg, I32F32)
    if e is None:
        e = i32max
    return U64F64.from_fixed(e, I32F32)


# -- Perquintill (sp-arithmetic) -----------------------------------------------------------
PERQ = 10**18


def perq_from_rational(p: int, q: int) -> int:
    """Perquintill::from_rational(p, q): rounds down; saturates at one."""
    if q == 0:
        return PERQ
    if p >= q:
        return PERQ
    return (p * PERQ) // q


def perbill_mul_ceil(parts: int, n: int) -> int:
    return -((-parts * n) // 10**9)


# -- safe-bigmath pow_ratio_scaled -------------------------------------------------------
_MAX_EXACT_EXPONENT = 1024
_DEFAULT_MAX_ITERS = 4096


def _div_floor(a: int, b: int) -> int:
    return a // b


def _round_to_precision(value: int, guard: int) -> int:
    # num-integer div_rem truncates toward zero.
    q = abs(value) // guard
    r = abs(value) - q * guard
    if value < 0:
        q, r = -q, -r
    if r != 0 and (abs(r) << 1) >= guard:
        q += 1 if r > 0 else -1
    return q


def _ln1p_fixed(x: int, scale: int, guard: int, max_iters: int) -> int:
    term = x
    result = term
    prev = _round_to_precision(result, guard)
    for n in range(2, max_iters + 1):
        term = _div_floor(term * x, scale)
        if term == 0:
            break
        nxt = _div_floor(term, n)
        if nxt == 0:
            break
        if n % 2 == 0:
            result -= nxt
        else:
            result += nxt
        rounded = _round_to_precision(result, guard)
        if abs(nxt) < guard or rounded == prev:
            break
        prev = rounded
    return result


def _exp_fixed(x: int, scale: int, guard: int, max_iters: int) -> int:
    term = scale
    result = term
    prev = _round_to_precision(result, guard)
    for n in range(1, max_iters + 1):
        term = _div_floor(term * x, scale * n)
        if term == 0:
            break
        result += term
        rounded = _round_to_precision(result, guard)
        if abs(term) < guard or rounded == prev:
            break
        prev = rounded
    return result


def _ln_biguint(value: int, internal_precision: int, internal_scale: int, guard: int,
                ln_two: int, max_iters: int) -> int:
    shift = max(value.bit_length() - 1, 0)
    mantissa = (value << internal_precision) >> shift
    half = internal_scale >> 1
    if mantissa >= internal_scale + half:
        mantissa >>= 1
        shift += 1
    ln_m = _ln1p_fixed(mantissa - internal_scale, internal_scale, guard, max_iters)
    return ln_m + ln_two * shift


def _nth_root_ratio_floor(num: int, den: int, q: int) -> int:
    if q == 0:
        return 0
    if q == 1:
        return num // den
    low, high = 0, 1
    while high**q * den <= num:
        high <<= 1
    while low < high:
        mid = (low + high + 1) >> 1
        if mid**q * den <= num:
            low = mid
        else:
            high = mid - 1
    return low


def pow_ratio_scaled(base_num: int, base_den: int, exp_num: int, exp_den: int,
                     precision: int, scale: int):
    """floor(scale * (base_num/base_den)^(exp_num/exp_den)) the way safe-bigmath does it."""
    if base_den == 0 or exp_den == 0:
        return None
    if base_num == 0:
        return 0
    if scale < 0 or base_num < 0 or base_den < 0:
        return None
    if exp_num == 0:
        return scale
    g = math.gcd(exp_num, exp_den)
    if g > 1:
        exp_num //= g
        exp_den //= g
    scale_bits = scale.bit_length()
    if exp_num.bit_length() <= 32 and exp_den.bit_length() <= 32:
        if exp_num <= _MAX_EXACT_EXPONENT and exp_den <= _MAX_EXACT_EXPONENT:
            target_num = base_num**exp_num * scale**exp_den
            target_den = base_den**exp_num
            return _nth_root_ratio_floor(target_num, target_den, exp_den)
    requested = max(precision, 32, scale_bits + 8)
    guard_bits = 24
    internal_precision = requested + guard_bits
    max_iters = max(min(_DEFAULT_MAX_ITERS, internal_precision + 128), 1)
    target_scale = 1 << requested
    guard = 1 << guard_bits
    internal_scale = target_scale << guard_bits
    ln_half = _ln1p_fixed(-(internal_scale >> 1), internal_scale, guard, max_iters)
    ln_two = -ln_half
    ln_num = _ln_biguint(base_num, internal_precision, internal_scale, guard, ln_two, max_iters)
    ln_den = _ln_biguint(base_den, internal_precision, internal_scale, guard, ln_two, max_iters)
    ln_base = ln_num - ln_den
    ln_scaled = _div_floor(ln_base * exp_num, exp_den)
    exp_fp = _exp_fixed(ln_scaled, internal_scale, guard, max_iters)
    exp_req = _round_to_precision(exp_fp, guard)
    return _div_floor(exp_req * scale, target_scale)
