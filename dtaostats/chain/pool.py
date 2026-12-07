"""Weighted (balancer) pool of a dynamic subnet: spot price, swaps, liquidity injection.

spec 498: pallets/swap/src/pallet/{balancer.rs, impls.rs, swap_step.rs}

    x = SubnetAlphaIn, y = SubnetTAO, q = SwapBalancer.quote (the TAO-side weight w2),
    1 - q = the alpha-side weight w1. The invariant is x^w1 * y^w2 = const.

    spot price              p = (w1 / w2) * (y / x)                       balancer.rs:220
    TAO in, alpha out       dx = x * (1 - (y / (y + dy))^(w2 / w1))        swap_step.rs:183
    alpha in, TAO out       dy = y * (1 - (x / (x + dx))^(w1 / w2))        swap_step.rs:227
    TAO to lift p to p'     dy = y * ((p' / p)^w1 - 1)                     balancer.rs:303
    alpha to drop p to p'   dx = x * ((p / p')^w2 - 1)                     balancer.rs:348

The chain evaluates the powers with 256-bit fixed point and floors every
amount to whole rao; here they are float64 with the same floors. Against the
integer-exact reference (tests/pool_exact.py) outputs agree to within 1 rao.
All functions take numpy arrays (or scalars) and return new values.
"""

import math

import numpy as np

MIN_WEIGHT = 0.01               # balancer.rs: weights stay in [0.01, 0.99]
MIN_RESERVE = 1_000_000.0       # runtime SwapMinimumReserve: output reserve floor, rao
MAX_IN_MULT = 1000.0            # swap_step.rs: input at most 1000x the input reserve


def spot(q, tao, alpha):
    """current_alpha_price (impls.rs:22) for mechanism-1 pools: TAO per alpha, 0 if empty."""
    alpha = np.asarray(alpha, dtype=float)
    safe = np.where(alpha > 0, alpha, 1.0)
    return np.where(alpha > 0, (1.0 - q) / q * tao / safe, 0.0)


def _one_minus_pow(base_num, base_den_extra, exponent):
    """1 - (n / (n + d))^e computed without cancellation: -expm1(e * log1p(-d / (n + d)))."""
    total = base_num + base_den_extra
    frac = np.divide(base_den_extra, total, out=np.zeros_like(total, dtype=float), where=total > 0)
    return -np.expm1(exponent * np.log1p(-frac))


def alpha_out_for_tao(q, tao, alpha, tao_paid):
    """Alpha a buy of `tao_paid` (net of fee) takes out of the pool. swap_step.rs:183"""
    return np.floor(alpha * _one_minus_pow(tao, tao_paid, q / (1.0 - q)))


def tao_out_for_alpha(q, tao, alpha, alpha_paid):
    """TAO a sale of `alpha_paid` (net of fee) takes out of the pool. swap_step.rs:227"""
    return np.floor(tao * _one_minus_pow(alpha, alpha_paid, (1.0 - q) / q))


def reweight(q, tao, alpha, tao_add, alpha_add):
    """New TAO weight that keeps the price when (tao_add, alpha_add) join the pool,
    and whether it stays within [0.01, 0.99]. update_weights_for_added_liquidity, balancer.rs:259"""
    q1 = (1.0 - q) * tao * (alpha + alpha_add)
    q2 = q * alpha * (tao + tao_add)
    total = q1 + q2
    new_q = np.divide(q2, total, out=np.full_like(total, 0.5, dtype=float), where=total > 0)
    ok = (new_q >= MIN_WEIGHT) & (1.0 - new_q >= MIN_WEIGHT)
    return new_q, ok


def add_liquidity(q, tao, alpha, tao_res, alpha_res, tao_add, alpha_add):
    """adjust_protocol_liquidity (impls.rs:99): add protocol liquidity without moving the price.

    The pending amounts (reservoir + new) join the pool if the reweighted pool keeps
    both weights within [0.01, 0.99]; otherwise only the alpha side, otherwise only
    the TAO side, and what cannot join waits in the reservoirs.
    Returns (new_q, tao_joined, alpha_joined, new_tao_res, new_alpha_res).
    The caller adds the joined amounts to the reserves.
    """
    pend_t = tao_res + tao_add
    pend_a = alpha_res + alpha_add
    q_both, ok_both = reweight(q, tao, alpha, pend_t, pend_a)
    if ok_both.all():                                   # the usual case: everything joins
        return q_both, pend_t, pend_a, np.zeros_like(pend_t), np.zeros_like(pend_a)
    zero = np.zeros_like(pend_t)
    q_alpha, ok_alpha = reweight(q, tao, alpha, zero, pend_a)
    q_tao, ok_tao = reweight(q, tao, alpha, pend_t, zero)
    use_alpha = ~ok_both & ok_alpha
    use_tao = ~ok_both & ~ok_alpha & ok_tao
    new_q = np.select([ok_both, use_alpha, use_tao], [q_both, q_alpha, q_tao], q)
    tao_join = np.where(ok_both | use_tao, pend_t, 0.0)
    alpha_join = np.where(ok_both | use_alpha, pend_a, 0.0)
    return new_q, tao_join, alpha_join, pend_t - tao_join, pend_a - alpha_join


def buy(q, tao, alpha, tao_paid):
    """A fee-free buy that fills in full (chain buys: max price, drop_fees; stake_utils.rs:988).
    Returns (tao_paid, alpha_bought), zero where the chain would refuse the swap:
    input over 1000x the TAO reserve, or less than MIN_RESERVE alpha in the pool."""
    ok = (tao_paid > 0) & (tao_paid <= MAX_IN_MULT * tao) & (alpha >= MIN_RESERVE)
    paid = np.where(ok, tao_paid, 0.0)
    got = np.where(ok, alpha_out_for_tao(q, tao, alpha, paid), 0.0)
    return paid, got


def sell(q, tao, alpha, alpha_paid):
    """A fee-free sale (root-dividend claims; claim_root.rs:2200). Chunks of at most
    1000x the alpha reserve, as `swap_basket_alpha_for_tao_chunks` does; the 1e-6
    TAO/alpha floor is not modelled (no live pool is near it).
    Returns (alpha_paid, tao_received), zero where the pool holds under MIN_RESERVE TAO."""
    ok = (alpha_paid > 0) & (tao >= MIN_RESERVE)
    paid = np.where(ok, alpha_paid, 0.0)
    got = np.where(ok, tao_out_for_alpha(q, tao, alpha, paid), 0.0)
    return paid, got


# --- the same formulas for one pool at a time (plain floats; per-subnet loops such as gamma) ---

def spot1(q, tao, alpha):
    return (1.0 - q) / q * tao / alpha if alpha > 0 else 0.0


def alpha_out_for_tao1(q, tao, alpha, tao_paid):
    return math.floor(alpha * -math.expm1(q / (1.0 - q) * math.log1p(-tao_paid / (tao + tao_paid)))) \
        if tao_paid > 0 else 0.0


def tao_out_for_alpha1(q, tao, alpha, alpha_paid):
    return math.floor(tao * -math.expm1((1.0 - q) / q * math.log1p(-alpha_paid / (alpha + alpha_paid)))) \
        if alpha_paid > 0 else 0.0


def tao_to_reach1(q, tao, p_now, p_target):
    return math.floor(tao * math.expm1((1.0 - q) * math.log(p_target / p_now))) \
        if p_now > 0 and p_target > p_now else 0.0


def alpha_to_reach1(q, alpha, p_now, p_target):
    return math.floor(alpha * math.expm1(q * math.log(p_now / p_target))) \
        if p_target > 0 and p_now > p_target else 0.0
