from dataclasses import dataclass

from .fixed import Q64, U128_MAX, q64_from_f32, udiv, umul

PERQUINTILL = 10**18
# The runtime casts the binary64 LN_2 constant to U64F64 before dividing.
FAST_WEIGHT = 0xB17217F7D1CF7800 // 600  # stake_utils.rs:116-121, subtensor/src/lib.rs:266


@dataclass(frozen=True)
class Pool:
    tao: int
    alpha: int
    quote_parts: int = PERQUINTILL // 2  # pallet/balancer.rs:83-89


def spot(mechanism: int, pool: Pool) -> int:
    """pallet/impls.rs:22-35, pallet/balancer.rs:110-117,220-228. U64F64 TAO/alpha."""
    if mechanism != 1:
        return Q64
    weight_ratio = udiv(PERQUINTILL - pool.quote_parts, pool.quote_parts, 64)
    return umul(weight_ratio, udiv(pool.tao, pool.alpha, 64), 64)


def effective_moving(netuid: int, mechanism: int, moving_price: int) -> int:
    """staking/stake_utils.rs:40-51. Stored I96F32 to effective U64F64."""
    return Q64 if netuid == 0 or mechanism == 0 else q64_from_f32(moving_price)


def prices_and_anchors(block: int, netuid: int, mechanism: int, pool: Pool, *,
                       moving_price: int, fast_price: int | None, gamma_price: int,
                       networks_added: bool, first_emission: int | None,
                       moving_alpha: int, halving_blocks: int,
                       post_coinbase_pool: Pool | None = None) -> dict:
    """runtime/src/lib.rs:2891-2907; block_step.rs:21-31,55-68; stake_utils.rs:53-137.

    The optional B+1 pool is at the anchor hook, after epoch and basket settlement.
    No projection is emitted until the caller supplies that phase.
    """
    price = spot(mechanism, pool)
    old = effective_moving(netuid, mechanism, moving_price)
    observed = dict(label="OBSERVED", block=block, netuid=netuid,
                    price=udiv(pool.tao, pool.alpha, 64) if pool.alpha else None,
                    trading_price=price, spot_rao_per_alpha=str(umul(price, 10**9 * Q64, 64) >> 64),
                    balancer_weight_parts=str(pool.quote_parts), moving_price=moving_price,
                    effective_moving_price=old, fast_moving_price=fast_price, gamma_price=gamma_price)
    result = {"observed": observed}
    if post_coinbase_pool is None:
        return result
    next_spot = spot(mechanism, post_coinbase_pool)
    if networks_added and netuid != 0:
        if mechanism == 1:
            if first_emission is not None:
                age = max(0, block + 1 - max(0, first_emission - 1)) * Q64
                ramp = udiv(age, min(U128_MAX, age + halving_blocks * Q64), 64)
                alpha = umul(q64_from_f32(moving_alpha), ramp, 64)
                new_term = umul(alpha, min(Q64, next_spot), 64)
                old_term = umul(max(0, Q64 - alpha), old, 64)
                moving_price = min(U128_MAX, new_term + old_term) >> 32
            if fast_price is None:
                fast_price = next_spot
            else:
                step = umul(abs(next_spot - fast_price), FAST_WEIGHT, 64)
                fast_price += step if next_spot >= fast_price else -step
        if gamma_price == 0:
            gamma_price = next_spot
        else:
            rise = min(max(0, next_spot - gamma_price), gamma_price)
            gamma_price = min(next_spot, gamma_price + umul(rise, FAST_WEIGHT, 64))
    result["next"] = dict(label="PROJECTED", block=block + 1, netuid=netuid,
                          trading_price=next_spot, moving_price=moving_price,
                          fast_moving_price=fast_price, gamma_price=gamma_price)
    return result
