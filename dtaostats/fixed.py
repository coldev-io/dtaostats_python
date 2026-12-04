"""Integer-exact reimplementation of the substrate-fixed operations the coinbase uses.

Every value is the raw bit integer of a fixed-point type (value * 2**frac_bits). We never use
Python floats on a path whose result the chain records, so our output matches the chain bit for
bit rather than to a rao or two.

Types used by the emission pipeline:
  I96F32  frac=32  signed   (SubnetMovingPrice, block-emission log2 domain)
  U64F64  frac=64  unsigned (shares, prices, emission gate)
  U96F32  frac=32  unsigned (subnet terms, dividends)
"""
from __future__ import annotations

FRAC_I96F32 = 32
FRAC_U64F64 = 64
FRAC_U96F32 = 32


def _rs(x: int) -> int:
    # substrate-fixed rs(): arithmetic right shift by one.
    return x >> 1


def _log2_inner(x: int, frac: int) -> int:
    """substrate-fixed transcendental::log2_inner on a value with `frac` fractional bits, x >= 1.0.
    Returns the bit integer of the result in the same fixed type."""
    one = 1 << frac
    two = 2 << frac
    result = 0
    while x >= two:
        result += 1
        x = _rs(x)
    if x == one:
        return result << frac
    for _ in range(frac):
        x = (x * x) >> frac          # x *= x  (fixed-point square)
        result <<= 1
        if x >= two:
            result |= 1
            x = _rs(x)
    return result


def log2_i96f32(x_bits: int) -> int:
    """transcendental::log2 for I96F32 (frac=32). x_bits must be > 0."""
    frac = FRAC_I96F32
    one = 1 << frac
    if x_bits < one:
        # D::from_num(1).checked_div(operand): ((1<<frac)<<frac)/x_bits, truncated toward zero.
        inv = (one << frac) // x_bits
        return -_log2_inner(inv, frac)
    return _log2_inner(x_bits, frac)


TOTAL_SUPPLY_RAO = 21_000_000_000_000_000           # TotalSupply type_value
HALF_SUPPLY_X2 = 2 * 10_500_000_000_000_000          # 2 * 10.5e15 in the formula
DEFAULT_BLOCK_EMISSION = 1_000_000_000                # DefaultBlockEmission (1 TAO in rao)


def block_emission_for_issuance(issuance: int) -> int:
    """pallet_subtensor::coinbase::block_emission::get_block_emission_for_issuance.

    Exact I96F32 port. `issuance` is in rao (TAO total issuance, or a subnet's alpha issuance).
    Returns the per-block emission in rao/alpha-rao.
    """
    frac = FRAC_I96F32
    if issuance >= TOTAL_SUPPLY_RAO:
        return 0
    one = 1 << frac
    ti = issuance << frac                                  # I96F32::saturating_from_num(issuance)
    half_x2 = HALF_SUPPLY_X2 << frac
    # total_issuance / (2 * 10.5e15)   -> I96F32 checked_div = (a<<frac)/b
    frac_term = (ti << frac) // half_x2
    denom = one - frac_term                                # 1 - frac_term
    # 1 / denom
    inv = (one << frac) // denom
    residual = log2_i96f32(inv)
    floored = residual >> frac if residual >= 0 else -((-residual) >> frac)  # floor() then int
    floored_int = floored                                  # already integer count
    # multiplier = 2^floored_int  (repeated saturating_mul in I96F32)
    multiplier = one
    for _ in range(floored_int):
        multiplier *= 2
    # block_emission_percentage = 1 / multiplier
    pct = (one << frac) // multiplier
    # block_emission = pct * DEFAULT_BLOCK_EMISSION   (fixed * int = pct_bits * int, then >>? no:
    #   saturating_mul(pct, I96F32::from_num(DEFAULT)) = (pct_bits * (DEFAULT<<frac)) >> frac)
    be = (pct * (DEFAULT_BLOCK_EMISSION << frac)) >> frac
    return be >> frac                                      # saturating_to_num::<u64>()


# ---- U64F64 helpers (emission gate / shares) ----

def u64f64(numer: int, denom: int) -> int:
    """(numer/denom) as U64F64 bits, truncated  -  matches saturating_from_num on an exact ratio
    only when used deliberately; prefer explicit mul/div below."""
    return (numer << FRAC_U64F64) // denom
