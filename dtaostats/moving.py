"""update_moving_price: the per-block SubnetMovingPrice EMA, using the POST-injection spot price.
frac handling: spot/old-MP/alpha in U64F64 (frac 64); SubnetMovingPrice stored as I96F32 (frac 32)."""
from __future__ import annotations
from .balancer import calculate_price

FRAC = 64
ONE = 1 << FRAC


def _sdiv(a, b):
    return (a << FRAC) // b if b else 0


def _smul(a, b):
    return (a * b) >> FRAC


def moving_alpha_price_u64f64(moving_price_i96f32_bits: int) -> int:
    # get_moving_alpha_price for mech-1: U64F64::saturating_from_num(I96F32 MP). neg -> 0 else <<32.
    if moving_price_i96f32_bits < 0:
        return 0
    return moving_price_i96f32_bits << 32


def new_moving_price(block, first_emission_block, halving_time, moving_alpha_i96f32,
                     old_mp_i96f32, spot_new_u64f64):
    """Returns new SubnetMovingPrice as I96F32 bits."""
    start_call_block = first_emission_block - 1
    blocks_since = (block - start_call_block) << FRAC            # U64F64::saturating_from_num(u64)
    halving = halving_time << FRAC
    ratio = _sdiv(blocks_since, blocks_since + halving)          # blocks_since / (blocks_since+halving)
    current_ma = moving_alpha_i96f32 << 32                       # I96F32 -> U64F64 (positive)
    alpha = _smul(current_ma, ratio)
    one_minus = ONE - alpha
    spot_capped = min(spot_new_u64f64, ONE)                      # min(spot, 1.0)
    current_price = _smul(alpha, spot_capped)
    current_moving = _smul(one_minus, moving_alpha_price_u64f64(old_mp_i96f32))
    total = current_price + current_moving                      # U64F64
    return total >> 32                                          # I96F32::saturating_from_num(U64F64)
