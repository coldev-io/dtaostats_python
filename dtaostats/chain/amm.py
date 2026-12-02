from dataclasses import dataclass

from .bigmath import pow_ratio_scaled
from .fixed import Q64, U64_MAX, U128_MAX, q64_from_f32, udiv, umul
from .phases import PRE

PERQUINTILL = 10**18
# The runtime casts the binary64 LN_2 constant to U64F64 before dividing.
FAST_WEIGHT = 0xB17217F7D1CF7800 // 600  # stake_utils.rs:116-121, subtensor/src/lib.rs:266


@dataclass(frozen=True)
class Pool:
    tao: int
    alpha: int
    quote_parts: int = PERQUINTILL // 2  # pallet/balancer.rs:83-89

    @property
    def base_parts(self):
        """pallet/balancer.rs:115-117. ONE.saturating_sub(quote)."""
        return max(0, PERQUINTILL - self.quote_parts)


def spot(mechanism: int, pool: Pool) -> int:
    """pallet/impls.rs:22-35, pallet/balancer.rs:110-117,220-228. U64F64 TAO/alpha."""
    if mechanism != 1:
        return Q64
    weight_ratio = udiv(pool.base_parts, pool.quote_parts, 64)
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


def _swap_output(reserve_in, reserve_out, amount, weight_in, weight_out):
    """sw/pallet/balancer.rs:139-212; swap_step.rs:183-195,227-238."""
    scaled = pow_ratio_scaled(reserve_in, min(U64_MAX, reserve_in + amount),
                              weight_in, weight_out, 256, PERQUINTILL)
    ratio = udiv(scaled, PERQUINTILL, 64) if scaled is not None and 0 <= scaled <= U64_MAX else 0
    return reserve_out * (Q64 - min(Q64, ratio)) >> 64


def liquidity_trial(pool, tao, alpha):
    """sw/pallet/balancer.rs:102-108,230-248,259-295. Perquintill::from_rational rounds down."""
    base_product = min(U128_MAX, pool.tao * (pool.alpha + alpha))
    quote_product = min(U128_MAX, pool.alpha * (pool.tao + tao))
    base = (base_product * pool.base_parts + PERQUINTILL // 2) // PERQUINTILL
    quote = (quote_product * pool.quote_parts + PERQUINTILL // 2) // PERQUINTILL
    total = min(U128_MAX, base + quote)
    weight = quote * PERQUINTILL // total if total else PERQUINTILL // 2
    if PERQUINTILL // 100 <= weight <= PERQUINTILL - PERQUINTILL // 100:
        return weight
    return None


def release_liquidity(pool, tao, alpha):
    """sw/pallet/impls.rs:104-172. Inputs include old reservoirs plus materialized deltas."""
    for dt, da in ((tao, alpha), (0, alpha), (tao, 0)):
        weight = liquidity_trial(pool, dt, da)
        if weight is not None:
            return dt, da, weight
    return 0, 0, pool.quote_parts


def _limit_input(numerator, denominator, reserve_in, weight_out):
    """sw/pallet/balancer.rs:303-339,348-384. Inverse limit power uses 1024 bits."""
    value = pow_ratio_scaled(numerator, denominator, weight_out, PERQUINTILL, 1024, PERQUINTILL)
    if value is None:
        return 0
    ratio = udiv(min(U64_MAX, max(0, value)), PERQUINTILL, 64)
    return min(U64_MAX, reserve_in * max(0, ratio - Q64) >> 64)


def swap_fill(block, pool, direction, gross_in, limit_rao_per_alpha, *,
              mechanism, fee_rate, initialized, drop_fees, simulate=False, exists=True):
    """One swap at the child hook. sw/pallet/impls.rs:245-297,302-385,460-477,496-524;
    swap_step.rs:49-77,88-150; staking/stake_utils.rs:995-1038,1052-1092.

    The result carries the persisted initialization state. Reserve movement and fee settlement
    belong to the caller. A simulated first swap prices with half weights and rolls back.
    """
    if direction not in ("buy", "sell"):
        raise ValueError("direction must be buy (TAO in) or sell (alpha in)")
    buy = direction == "buy"
    record = dict(block=block + 1, phase=PRE, fee_asset="TAO" if buy else "alpha",
                  input_asset="TAO" if buy else "alpha", output_asset="alpha" if buy else "TAO",
                  initialized=initialized, quote_parts=pool.quote_parts, error=None,
                  paid_in_rao="0", paid_out_rao="0", fee_paid_rao="0", fee_to_author_rao="0")
    if mechanism != 1:
        amount = 0 if simulate and not exists else gross_in
        return record | dict(paid_in_rao=str(amount), paid_out_rao=str(amount))
    rate = 0 if drop_fees else fee_rate
    fee = gross_in * udiv(rate, 65535, 64) >> 64
    requested = gross_in - fee
    reserve_in, reserve_out = (pool.tao, pool.alpha) if buy else (pool.alpha, pool.tao)
    if requested > min(U64_MAX, reserve_in * 1000):
        return record | {"error": "SwapInputTooLarge"}
    if reserve_out < 1_000_000:  # runtime/src/lib.rs:1174
        return record | {"error": "ReservesTooLow"}
    working = pool if initialized else Pool(pool.tao, pool.alpha)
    current = spot(mechanism, working)
    limit = udiv(limit_rao_per_alpha, 10**9, 64)
    if (buy and current >= limit) or (not buy and current <= limit):
        return record | {"error": "PriceLimitExceeded"}
    weights = (working.quote_parts, working.base_parts) if buy else (working.base_parts, working.quote_parts)
    paid = requested
    out = _swap_output(reserve_in, reserve_out, requested, *weights)
    new_in = min(U64_MAX, reserve_in + requested)
    new_out = max(0, reserve_out - out)
    target_pool = Pool(new_in, new_out, working.quote_parts) if buy else Pool(new_out, new_in, working.quote_parts)
    target = spot(mechanism, target_pool)
    if (buy and target > limit) or (not buy and target < limit):
        num, den = (limit, current) if buy else (current, limit)
        paid = _limit_input(num, den, reserve_in, weights[1])
        fee = min(U64_MAX, paid * udiv(rate, 65535 - rate, 64) >> 64)
        if paid != requested:
            out = _swap_output(reserve_in, reserve_out, paid, *weights)
    if paid and not out:
        return record | {"error": "ReservesTooLow"}
    if not simulate:
        record.update(initialized=True, quote_parts=working.quote_parts)
        if out > reserve_out:
            return record | {"error": "InsufficientLiquidity"}
    return record | dict(paid_in_rao=str(paid), paid_out_rao=str(out), fee_paid_rao=str(fee),
                         fee_to_author_rao=str(fee if paid else 0))
