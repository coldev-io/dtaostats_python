"""Pure-float mirrors of the subtensor coinbase/swap arithmetic (spec 498; the code
mirrored here is identical in spec 497).

Every function names the Rust function it mirrors. Inputs are plain floats or
numpy arrays (vectorised over subnets); balances are in TAO / alpha units, not
rao. The chain computes in fixed point (U96F32, U64F64, Perquintill); doubles
reproduce those results to ~1e-12 relative, far below anything displayed.
"""
from __future__ import annotations

import math

import numpy as np

TOTAL_SUPPLY = 21_000_000.0
BLOCKS_PER_DAY = 7200
EMISSION_BAR_UPDATE_INTERVAL = 360       # subnet_emissions.rs
DEFAULT_OWNER_SHARE = 11_796 / 65_535    # runtime: SubtensorInitialSubnetOwnerCut
DEFAULT_VALIDATOR_SHARE = (1.0 - DEFAULT_OWNER_SHARE) / 2   # emission_weights.rs
DEFAULT_DELEGATE_TAKE = 11_796 / 65_535  # runtime: SubtensorInitialDefaultTake
MIN_BALANCER_WEIGHT = 0.01               # swap/balancer.rs MIN_WEIGHT
ONE_YEAR_BLOCKS = 7200 * 365 + 1800      # staking/lock.rs ONE_YEAR
OWNER_TAKEOVER_SHARE = 0.18              # lock.rs change_subnet_owner_if_needed
FAST_EMA_HALF_LIFE = 600                 # lib.rs BASKET_FAST_EMA_HALF_LIFE_BLOCKS
BASKET_DIVIDEND_BAND = 0.02              # basket_flush.rs BASKET_DIVIDEND_REFERENCE_BAND_BPS,
                                         # lib.rs BASKET_DIVIDEND_MINT_IMPACT_BPS (200 bps)
BASKET_NAV_BAND = 0.001                  # lib.rs BASKET_DIVIDEND_PRICE_IMPACT_BPS (10 bps)


# ---------------------------------------------------------------- emission ---

def block_emission_for_issuance(issuance):
    """coinbase/block_emission.rs::get_block_emission_for_issuance (1.0 = DefaultBlockEmission).

    Emission halves each time issuance crosses 1/2, 3/4, 7/8 ... of the 21M supply.
    Used for TAO (TotalIssuance) and, per subnet, for alpha (alpha issuance).
    """
    if np.ndim(issuance) == 0:
        frac = issuance / TOTAL_SUPPLY
        return 0.0 if frac >= 1.0 else 0.5 ** math.floor(-math.log2(1.0 - max(frac, 0.0)))
    frac = np.clip(np.asarray(issuance, dtype=float) / TOTAL_SUPPLY, 0.0, 1.0)
    residual = np.floor(-np.log2(np.maximum(1.0 - frac, 2.0**-60)))
    return np.where(frac >= 1.0, 0.0, 0.5 ** residual)


def root_proportion(root_tao, tao_weight, alpha_issuance):
    """coinbase/block_step.rs::root_proportion: x/(x+A), x = root_tao*TaoWeight."""
    x = root_tao * tao_weight
    return np.where(x + alpha_issuance > 0, x / np.maximum(x + alpha_issuance, 1e-300), 0.0)


def root_emission_share(validator_share, root_prop):
    """emission_weights.rs::get_root_emission_share: min(V, V0 * root_prop).

    Root is paid off the top of the subnet's validator slot at the *baseline*
    rate of a default-split subnet, independent of the owner's chosen split.
    """
    return np.minimum(validator_share, DEFAULT_VALIDATOR_SHARE * root_prop)


# ---------------------------------------------------------- emission shares ---

def _normalise(v, fallback):
    """v / sum(v) along the last axis; rows summing to zero take `fallback`."""
    total = v.sum(axis=-1, keepdims=True)
    return np.where(total > 0, v / np.where(total > 0, total, 1.0), fallback)


def price_shares(moving_prices):
    """subnet_emissions.rs::get_shares_price_ema: EMA price / sum(EMA prices)."""
    return _normalise(moving_prices, 0.0)


def scale_by_miner_burn(shares, miner_burned):
    """subnet_emissions.rs::scale_price_shares_by_miner_burn (all-zero -> keep price shares)."""
    return _normalise(shares * (1.0 - np.minimum(miner_burned, 1.0)), shares)


def emission_gate_bar(shares, rank: int, quantile: float) -> float:
    """subnet_emissions.rs::maybe_update_emission_gate_bar (the recomputation itself).

    Rank mode (rank > 0): the rank-th largest positive share. Quantile mode:
    the share at which the descending cumulative sum crosses `quantile`.
    """
    s = np.sort(shares)[::-1]
    if rank > 0:
        pos = s[s > 0]
        if len(pos) == 0:
            return 0.0
        return float(pos[rank - 1] if len(pos) >= rank else pos[-1])
    if len(s) == 0:
        return 0.0
    crossing = int(np.searchsorted(np.cumsum(s), quantile))
    return float(s[min(crossing, len(s) - 1)])


def apply_emission_gate(shares, theta, h: float):
    """subnet_emissions.rs::apply_emission_gate: s * 1/(1+(theta/s)^h), renormalised.

    The Hill gate passes 1/2 at the bar, ~1 well above it and ~0 well below it.
    `theta` may be a scalar or broadcast against `shares` (one bar per row).
    """
    theta = np.asarray(theta, dtype=float)
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        ratio = np.where(shares > 0, theta / np.where(shares > 0, shares, 1.0), np.inf)
        # safe_pow returns 0 when theta/s underflows I32F32 (gate -> 1) and saturates at i32::MAX
        powed = np.where(ratio < 2.0**-32, 0.0, np.minimum(ratio ** h, 2.0**31 - 1))
        gated = np.where(shares > 0, shares / (1.0 + powed), 0.0)
    gated = np.where(theta > 0, gated, shares)   # a zero bar disables the gate
    return _normalise(gated, shares)


def redistribute_disabled(shares, enabled):
    """get_subnet_block_emissions: emission-disabled subnets get zero, the rest renormalise."""
    if enabled.all():
        return shares
    return _normalise(np.where(enabled, shares, 0.0), 0.0)


def subnet_emission_shares(moving_prices, miner_burned, emission_enabled, theta, h):
    """subnet_emissions.rs::get_shares + get_subnet_block_emissions share handling.

    Returns (final shares, pre-gate shares).
    """
    pre_gate = scale_by_miner_burn(price_shares(moving_prices), miner_burned)
    gated = apply_emission_gate(pre_gate, theta, h)
    return redistribute_disabled(gated, emission_enabled), pre_gate


def subnet_terms(tao_emission, price, alpha_emission, root_prop):
    """run_coinbase.rs::get_subnet_terms -> (tao_in, alpha_in, excess_tao).

    TAO emission is injected with alpha at the current price, but alpha
    injection is capped at root_prop * alpha_emission; TAO that cannot be
    matched becomes *excess* and buys alpha from the pool (a "chain buy").
    """
    with np.errstate(divide="ignore", invalid="ignore"):
        alpha_in = np.where(price > 0, tao_emission / np.where(price > 0, price, 1.0), 0.0)
    cap = root_prop * alpha_emission
    capped = alpha_in > cap
    alpha_in = np.where(capped, cap, alpha_in)
    tao_in = np.where(capped, cap * price, tao_emission)
    return tao_in, alpha_in, np.maximum(tao_emission - tao_in, 0.0)


def next_block_emission(sn, block: int):
    """The coinbase of ``block`` from the state at the end of ``block - 1`` (``sn``):
    returns (tao_in, alpha_in, excess_tao, gate bar used), per subnet in TAO / alpha.

    Mirrors run_coinbase.rs (get_shares -> get_subnet_block_emissions -> get_subnet_terms),
    including the 360-block gate-bar refresh. The pool price is truncated to U96F32 and the
    root proportion recomputed, as in get_subnet_terms. tests/test_replay.py checks it
    against the values the chain recorded at the next block.
    """
    mp = np.where(sn.emit, sn.moving_price, 0.0)
    pre_gate = scale_by_miner_burn(price_shares(mp), np.where(sn.emit, sn.miner_burned, 1.0))
    bar = sn.gate_bar
    if block % EMISSION_BAR_UPDATE_INTERVAL == 0 or bar <= 0:
        fresh = emission_gate_bar(pre_gate[sn.emit], sn.bar_rank, sn.bar_quantile)
        bar = fresh if fresh > 0 else bar
    shares = redistribute_disabled(apply_emission_gate(pre_gate, bar, sn.gate_exponent),
                                   sn.emit & sn.emission_enabled)
    tao = block_emission_for_issuance(sn.tao_issuance) * shares
    price = np.floor(balancer_price(sn.x, sn.y, sn.w) * 2.0**32) / 2.0**32
    # get_subnet_terms computes root_proportion from the current state; the stored RootProp
    # was written before the previous block's extrinsics, which may have moved root stake
    # or a subnet's alpha issuance
    root_prop = root_proportion(sn.root_tao, sn.tao_weight, sn.issuance)
    tao_in, alpha_in, excess = subnet_terms(tao, price, block_emission_for_issuance(sn.issuance),
                                            root_prop)
    return tao_in, alpha_in, excess, bar


def update_moving_price(moving, spot, blocks_since_start, halving_blocks, moving_alpha, steps=1):
    """staking/stake_utils.rs::update_moving_price, applied `steps` blocks at once.

    alpha = SubnetMovingAlpha * b/(b+h); the spot fed in is clamped to 1.0.
    """
    a = moving_alpha * blocks_since_start / (blocks_since_start + halving_blocks)
    keep = (1.0 - a) ** steps
    return keep * moving + (1.0 - keep) * np.minimum(spot, 1.0)


# ------------------------------------------------------------- balancer AMM ---
# swap/src/pallet/balancer.rs. x = alpha reserve, y = TAO reserve, w = quote (TAO) weight.

def update_fast_price(fast, spot, steps=1):
    """stake_utils.rs::update_fast_moving_price, `steps` blocks at constant spot."""
    keep = (1.0 - np.log(2.0) / FAST_EMA_HALF_LIFE) ** steps
    return spot + (fast - spot) * keep


def basket_admits(fast, spot, queue, holdings, root_slot):
    """Which validators' basket deposits pass ensure_basket_dividend_price_impact
    (basket_flush.rs). Prices are per subnet (..., n); queue and holdings per validator
    (..., hotkeys, n) in alpha, root_slot (hotkeys,) in TAO. Each credit and holding is
    valued at spot and referenced at value * fast/spot (only outside the +-2 % band for
    holdings). A batch is refused when the gross incoming error exceeds 2 % of its
    reference, or when out-of-band holdings move the fund's NAV by more than 0.1 %.
    Returns (..., hotkeys) flags."""
    with np.errstate(divide="ignore", invalid="ignore"):
        ref = np.where(spot > 0, fast / np.where(spot > 0, spot, 1.0), 1.0)
    err = np.abs(ref - 1.0)
    out = err > BASKET_DIVIDEND_BAND * np.minimum(ref, 1.0)
    dot = lambda m, v: (m @ v[..., None])[..., 0]     # sum over subnets, per hotkey
    incoming = dot(queue, spot * err) <= BASKET_DIVIDEND_BAND * dot(queue, spot * ref) + 1e-12
    nav_ref = root_slot + dot(holdings, spot * np.where(out, ref, 1.0))
    nav = dot(holdings, spot * err * out) <= BASKET_NAV_BAND * nav_ref + 1e-12
    return incoming & nav


def balancer_price(x, y, w):
    """Balancer::calculate_price: (w1/w2) * y/x."""
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(x > 0, (1.0 - w) / w * y / np.where(x > 0, x, 1.0), 0.0)


def tao_out_for_alpha(x, y, w, dx):
    """BasicSwapStep<Alpha,Tao>::convert_deltas: dy = y * (1 - (x/(x+dx))^(w1/w2))."""
    return y * (1.0 - (x / (x + dx)) ** ((1.0 - w) / w))


def alpha_out_for_tao(x, y, w, dy):
    """BasicSwapStep<Tao,Alpha>::convert_deltas: dx = x * (1 - (y/(y+dy))^(w2/w1))."""
    return x * (1.0 - (y / (y + dy)) ** (w / (1.0 - w)))


def weight_after_liquidity(x, y, w, dx, dy):
    """Balancer::update_weights_for_added_liquidity: new quote weight that keeps the price.

    new_w = w*x*(y+dy) / ((1-w)*y*(x+dx) + w*x*(y+dy)). Returns NaN where the
    new weight leaves [0.01, 0.99] (the chain then parks the liquidity in a
    reservoir, see impls.rs::adjust_protocol_liquidity).
    """
    q1 = (1.0 - w) * y * (x + dx)
    q2 = w * x * (y + dy)
    new_w = np.where(q1 + q2 > 0, q2 / np.where(q1 + q2 > 0, q1 + q2, 1.0), 0.5)
    ok = (new_w >= MIN_BALANCER_WEIGHT) & (new_w <= 1.0 - MIN_BALANCER_WEIGHT)
    return np.where(ok, new_w, np.nan)


def tao_left_after_selling(x, y, w, dx):
    """TAO remaining in the pool after `dx` alpha is sold into it (no fees)."""
    return y - tao_out_for_alpha(x, y, w, dx)


def equilibrium(x, y, w, held):
    """Pool state where spot price equals the liquidation price TAO_in / alpha_held.

    Trades conserve x + held (alpha moves between pool and holders). With
    p = (w1/w2) y/x and liq = y/held, equality needs held = (w2/w1) x, i.e.
    x_eq = w1 * (x + held). y follows from the invariant y x^(w1/w2) = const.
    Returns (x_eq, y_eq, price_eq).
    """
    s = x + held
    x_eq = (1.0 - w) * s
    y_eq = y * (x / x_eq) ** ((1.0 - w) / w)
    return x_eq, y_eq, balancer_price(x_eq, y_eq, w)


def fee_fraction(fee_rate_u16):
    """swap impls.rs::calculate_fee_amount: FeeRate / u16::MAX of the input."""
    return fee_rate_u16 / 65535.0


def is_finite(v) -> bool:
    return v is not None and not (isinstance(v, float) and (math.isnan(v) or math.isinf(v)))
