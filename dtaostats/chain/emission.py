"""How much TAO and alpha a block creates, and how the TAO is shared among subnets.

spec 498:
  block_emission        coinbase/block_emission.rs:38   get_block_emission_for_issuance
  emit_set              coinbase/subnet_emissions.rs:21  get_subnets_to_emit_to
  tao_shares            coinbase/subnet_emissions.rs:34, 354-538
                        (EMA prices -> x (1 - MinerBurned) -> emission gate -> emission enabled)
  root_proportion       coinbase/block_step.rs:89
  subnet_terms          coinbase/run_coinbase.rs:233     get_subnet_terms
"""

import numpy as np

from .state import TWO32, floor32

SUPPLY = 21_000_000e9            # rao; TAO and every subnet's alpha share the curve
BAR_INTERVAL = 360               # EMISSION_BAR_UPDATE_INTERVAL, subnet_emissions.rs:398
I32F32_MAX = float((1 << 63) - 1) / TWO32
# substrate_fixed's ln(x) = log2(x) / LOG2_E with LOG2_E kept to 23 fraction bits
# (transcendental.rs: I9F23); the gate inherits that constant's ~8e-8 relative error.
LOG2_E_I9F23 = (0xB8AA_3B29_5C17_F0BB_BE87_FED0_691D_3E88 >> 104) / float(1 << 23)


def block_emission(issuance):
    """1e9 rao per block, halved each time issuance covers half of what remains of 21M:
    floor(1e9 / 2^k) with k = floor(log2(1 / (1 - issuance / 21M))); 0 at 21M."""
    x = np.asarray(issuance, dtype=float) / SUPPLY
    with np.errstate(divide="ignore", invalid="ignore"):
        k = np.floor(np.log2(1.0 / (1.0 - np.minimum(x, 0.999999999999))))
    return np.where(x >= 1.0, 0.0, np.floor(1e9 / np.exp2(np.maximum(k, 0.0))))


def emit_set(st):
    """Subnets that receive emission: started, subtoken enabled, registration allowed."""
    return st.started & st.subtoken & st.reg_allowed


def moving_prices(st):
    """get_moving_alpha_price (stake_utils.rs:40): the slow EMA, >= 0; 1 for non-dynamic subnets."""
    return np.where(st.dynamic, np.maximum(st.ema, 0.0), 1.0)


def root_sell_flag(st, emit):
    """Root alpha is paid out only while the EMA prices sum above 1 (run_coinbase.rs:581)."""
    return moving_prices(st)[emit].sum() > 1.0


def _bar(shares, rank, quantile):
    """maybe_update_emission_gate_bar (subnet_emissions.rs:415): the `rank`-th largest positive
    share (the smallest one if fewer), or with rank 0 the share where the running total
    of the largest shares crosses `quantile`."""
    desc = np.sort(shares)[::-1]
    pos = desc[desc > 0]
    if rank > 0:
        return pos[rank - 1] if len(pos) >= rank else (pos[-1] if len(pos) else 0.0)
    crossing = np.nonzero(np.cumsum(desc) >= quantile)[0]
    return desc[crossing[0]] if len(crossing) else (desc[-1] if len(desc) else 0.0)


def tao_shares(st, emit, block, k=1):
    """Each subnet's fraction of the block's TAO (get_subnet_block_emissions, :34).

    Shares follow the EMA prices, scaled by (1 - MinerBurned) and renormalised, then pass
    a Hill gate s^h / (s^h + theta^h) whose bar theta is refreshed every 360 blocks
    (or while unset). Subnets with emission disabled get nothing; the rest is renormalised.
    `block` is the last block of the step; `k` blocks are covered.
    """
    p = np.where(emit, moving_prices(st), 0.0)
    total = p.sum()
    s = p / total if total > 0 else p
    weighted = s * (1.0 - np.minimum(st.miner_burned, 1.0))
    if weighted.sum() > 0:
        s = weighted / weighted.sum()

    bar_due = (block // BAR_INTERVAL) != ((block - k) // BAR_INTERVAL)
    if st.gate_bar <= 0 or bar_due:
        theta = _bar(s[emit], st.bar_rank, st.bar_quantile)
        if theta > 0:
            st.gate_bar = theta
    if st.gate_bar > 0:
        ungated = s
        with np.errstate(divide="ignore", over="ignore"):
            ratio = np.where(s > 0, np.floor(np.minimum(st.gate_bar / np.where(s > 0, s, 1), I32F32_MAX) * TWO32) / TWO32, 0.0)
            ln_ratio = np.log2(np.where(ratio > 0, ratio, 1.0)) / LOG2_E_I9F23
            power = np.where(ratio > 0, np.minimum(np.exp(st.gate_exponent * ln_ratio), I32F32_MAX), 0.0)
        s = np.where(s > 0, s / (1.0 + power), 0.0)
        s = s / s.sum() if s.sum() > 0 else ungated

    enabled = emit & st.emission_on
    if (emit & ~st.emission_on).any():
        total = s[enabled].sum()
        s = np.where(enabled, s / total, 0.0) if total > 0 else np.zeros_like(s)
    return s


def root_proportion(st, issuance):
    """x / (x + A), x = root TAO x TaoWeight, A = the subnet's alpha issuance (U96F32)."""
    x = floor32(st.root_tao * st.tao_weight)
    return floor32(x / (x + issuance))


def subnet_terms(st, tao_emission, emit, k=1):
    """get_subnet_terms (run_coinbase.rs:233), on the state before this block's injection.

    alpha_in = TAO emission / price, capped at root proportion x alpha emission; when capped,
    tao_in = alpha_in x price and the rest of the TAO ('excess') becomes a chain buy.
    Returns (tao_in, alpha_in, alpha_out, excess), zero outside `emit`.
    """
    issuance = st.issuance()
    alpha_out = np.where(emit, block_emission(issuance) * k, 0.0)
    price = np.where(st.dynamic, floor32(st.spot()), 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        alpha_in = np.where(price > 0, floor32(tao_emission / np.where(price > 0, price, 1)), 0.0)
    cap = floor32(root_proportion(st, issuance) * alpha_out)
    capped = alpha_in > cap
    alpha_in = np.where(capped, cap, alpha_in)
    tao_in = np.where(capped, floor32(cap * price), tao_emission)
    excess = np.maximum(tao_emission - tao_in, 0.0)
    z = np.where(emit, 1.0, 0.0)
    return tao_in * z, alpha_in * z, alpha_out, excess * z
