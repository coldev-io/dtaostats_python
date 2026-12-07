"""Gamma emission: a subnet's gamma shares of its alpha emission are sold at its epoch and the
TAO buys and burns the target subnet's alpha (credited to the source owner as gamma).

spec 498: subnets/gamma.rs:306 allot_gamma_emission, :330 mint_gamma_emission,
          :344 mint_gamma_emission_share, :284 price limits; subnets/tao_usd_price.rs:11-27.

Each (source, target) conversion is all-or-nothing, like the chain's storage transaction:
nothing changes unless every check passes.
"""

import math

from . import pool

SLIPPAGE_BPS = 200               # GAMMA_EMISSION_MAX_SLIPPAGE_BPS
MIN_GAMMA = 1e8                  # MIN_GAMMA_AMOUNT, 0.1 gamma
PRICE_MAX_AGE = 300              # TAO_USD_PRICE_MAX_AGE, blocks
PRICE_STEP_PERBILL = 66_000      # TAO_USD_PRICE_MAX_STEP, per block


def usd_price(tao_usd, block):
    """The oracle price a mint at `block` uses, or None when stale (tao_usd_price.rs:11-27)."""
    if not tao_usd or block - tao_usd["fed_at"] > PRICE_MAX_AGE:
        return None
    a = tao_usd["accepted"]
    step = -(-a * PRICE_STEP_PERBILL // 1_000_000_000)
    return min(a + step * max(block - tao_usd["fed_at"], 0), tao_usd["feed"])


def allot(st, s):
    """Move the source's pending gamma alpha to each target's unconverted balance, pro rata."""
    shares = st.gamma_splits.get(s)
    pending = int(st.pend["G"][s])
    total = min(sum(sh for _, sh in shares or []), (1 << 64) - 1)
    if not shares or pending == 0 or total == 0:
        return
    given = 0
    for t, sh in shares:
        a = pending * sh // total
        st.unconverted[(s, t)] = st.unconverted.get((s, t), 0.0) + a
        given += a
    st.pend["G"][s] = pending - given


def _spot(st, n):
    return pool.spot1(st.q[n], st.tao[n], st.alpha_in[n]) if st.dynamic[n] else 1.0


def _limit(price, bps):
    """A price limit as the chain passes it: whole rao per alpha (gamma.rs:284-302)."""
    return math.floor(price * bps / 10_000 * 1e9) / 1e9


def convert(st, s, usd):
    """Try each of the source's targets in order; returns alpha sold on the source."""
    sold = 0.0
    for t, _ in st.gamma_splits.get(s, []):
        sold += _convert_one(st, s, t, usd)
    return sold


def _convert_one(st, s, t, usd):
    left = st.unconverted.get((s, t), 0.0)
    if left <= 0 or not st.subtoken[s] or t is None or not st.subtoken[t]:
        return 0.0
    if not (st.gamma_on and st.gamma_target_on[t]) or usd is None:
        return 0.0
    if math.isnan(st.fast[s]) or math.isnan(st.fast[t]):
        return 0.0
    ps, pt = _spot(st, s), _spot(st, t)
    floor_s = _limit(max(st.fast[s], ps), 10_000 - SLIPPAGE_BPS)
    ceil_t = _limit(min(st.fast[t], pt), 10_000 + SLIPPAGE_BPS)

    # Room: TAO the target pool takes before its price reaches the ceiling (get_max_amount_add),
    # expressed as source alpha at the source spot.
    if not (pt < ceil_t) or st.alpha_in[t] < pool.MIN_RESERVE or ps <= 0:
        return 0.0
    rate_t = st.fee[t] * 65535.0
    d = pool.tao_to_reach1(st.q[t], st.tao[t], pt, ceil_t)
    max_add = d + math.floor(d * rate_t / (65535.0 - rate_t))
    room = min(math.floor(max_add / ps), pool.MAX_IN_MULT * st.alpha_in[s])
    amount = min(left, room)
    mark = min(st.gprice[t], pt)

    # 1. Sell source alpha, with fee, not below the floor (partial fill at the floor).
    if not (ps > floor_s) or st.tao[s] < pool.MIN_RESERVE or amount <= 0:
        return 0.0
    rate_s = st.fee[s] * 65535.0
    fee = math.floor(amount * st.fee[s])
    paid = amount - fee
    out = pool.tao_out_for_alpha1(st.q[s], st.tao[s], st.alpha_in[s], paid)
    if pool.spot1(st.q[s], st.tao[s] - out, st.alpha_in[s] + paid) < floor_s:
        paid = pool.alpha_to_reach1(st.q[s], st.alpha_in[s], ps, floor_s)
        fee = math.floor(paid * rate_s / (65535.0 - rate_s))
        out = pool.tao_out_for_alpha1(st.q[s], st.tao[s], st.alpha_in[s], paid)
    if paid > 0 and out <= 0:
        return 0.0
    # the fee alpha is sold fee-free for the block author (stake_utils.rs:1138)
    fee_out = pool.tao_out_for_alpha1(st.q[s], st.tao[s] - out, st.alpha_in[s] + paid, fee)

    # 2. Buy target alpha with the proceeds, with fee, and burn it.
    fee_t = math.floor(out * st.fee[t])
    bought = pool.alpha_out_for_tao1(st.q[t], st.tao[t], st.alpha_in[t], out - fee_t)
    gamma = math.floor(math.floor(mark * bought) * usd / 1e9)
    if out > 0 and bought <= 0 or gamma < MIN_GAMMA:
        return 0.0

    # All checks passed: apply.
    st.alpha_in[s] += paid + fee
    st.alpha_out[s] -= paid + fee
    st.tao[s] -= out + fee_out
    st.alpha_in[t] -= bought
    st.alpha_out[t] += bought            # burned, but still counted in SubnetAlphaOut
    st.tao[t] += out - fee_t
    st.acc["burned"][t] += bought
    st.acc["gamma_sold_alpha"][s] += paid + fee
    st.acc["gamma_bought_alpha"][t] += bought
    st.unconverted[(s, t)] = left - (paid + fee)
    return paid + fee
