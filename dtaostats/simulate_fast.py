"""Fast vectorized (numpy float64) no-trading forecast, for the 1d/1w/4w horizon projection.

Current-block values are produced by the exact integer engine (simulate.py); multi-week horizons
are an inherently approximate projection, so this path trades the last ULP for ~100x speed by
running the same coinbase logic across all subnets at once in float64. Agreement with the exact
engine is ~1e-7 relative over a day (devtools/compare_fast.py); only the projected yields use it.
"""
from __future__ import annotations
import numpy as np

PERQUINTILL = 1e18
U64_MAX = float((1 << 64) - 1)
EMISSION_ONE = float((1 << 64) - 1)
HALF_SUPPLY_X2 = 2 * 10_500_000_000_000_000.0
TOTAL_SUPPLY = 21_000_000_000_000_000.0
_OWNER = 11796 * EMISSION_ONE / 65535
_DEFAULT_VAL_FRAC = ((EMISSION_ONE - _OWNER) / 2) / EMISSION_ONE


def block_emission(issuance):
    iss = np.asarray(issuance, dtype=float)
    frac = np.clip(iss / HALF_SUPPLY_X2, 0.0, 1.0 - 1e-18)
    floored = np.floor(np.log2(1.0 / (1.0 - frac)))
    be = 1e9 * np.power(2.0, -floored)
    return np.where(iss >= TOTAL_SUPPLY, 0.0, be)


def spot_price(quote, alpha_reserve, tao_reserve):
    w1 = PERQUINTILL - quote
    with np.errstate(divide="ignore", invalid="ignore"):
        p = (w1 / quote) * (tao_reserve / alpha_reserve)
    return np.where(alpha_reserve > 0, p, 0.0)


class FastState:
    """Column arrays over all subnets (index-aligned)."""
    def __init__(s, cs):
        subs = [cs.subnets[nu] for nu in sorted(cs.subnets) if nu != 0]
        s.nu = np.array([x.netuid for x in subs])
        s.mech = np.array([x.mechanism for x in subs])
        s.alpha_in = np.array([float(x.alpha_in) for x in subs])
        s.tao = np.array([float(x.tao) for x in subs])
        s.alpha_out = np.array([float(x.alpha_out) for x in subs])
        s.aresv = np.array([float(x.alpha_reservoir) for x in subs])
        s.tresv = np.array([float(x.tao_reservoir) for x in subs])
        s.quote = np.array([float(x.quote_weight) for x in subs])
        s.mp = np.array([x.moving_price / 2**32 for x in subs])          # real-valued moving price
        ew = np.array([x.emission_weights for x in subs], dtype=float)
        s.w_recycle = ew[:, 1]; s.w_owner = ew[:, 2]; s.w_val = ew[:, 3]; s.w_miner = ew[:, 4]
        s.miner_burned = np.array([x.miner_burned / 2**32 for x in subs])
        s.tempo = np.array([x.tempo for x in subs])
        s.first = np.array([(x.first_emission or cs.block) for x in subs], dtype=float)
        s.halving = np.array([float(x.halving) for x in subs])
        s.enabled = np.array([x.enabled for x in subs])
        s.eligible = np.array([x.eligible for x in subs])
        s.last_epoch = np.array([float(x.last_epoch_block) for x in subs])
        s.pending_server = np.zeros(len(subs))
        s.block = cs.block
        s.total_issuance = float(cs.total_issuance)
        s.tao_weight = float(cs.tao_weight) / U64_MAX
        s.gate_bar = cs.gate_bar / 2**64
        s.gate_exp = cs.gate_exp / 2**64
        s.bar_rank = cs.bar_rank
        s.moving_alpha = cs.moving_alpha / 2**32
        s.root_tao = float(cs.root_tao)

    def step(s, actors, miners_sell=False):
        el = s.eligible
        mp = np.where(s.mech == 1, s.mp, 1.0)
        mp_el = np.where(el, mp, 0.0)
        be_tao = float(block_emission(np.array([s.total_issuance]))[0])
        # shares: price-EMA -> (1-miner_burned) -> gate
        tot = mp_el.sum()
        share = np.where(el, mp_el / tot if tot else 0.0, 0.0)
        share = share * (1.0 - np.minimum(s.miner_burned, 1.0))
        tw = share.sum()
        share = share / tw if tw else share
        if s.block % 360 == 0 or s.gate_bar <= 0:
            pos = np.sort(share[share > 0])[::-1]
            s.gate_bar = pos[s.bar_rank - 1] if len(pos) >= s.bar_rank else (pos[-1] if len(pos) else 0.0)
        if s.gate_bar > 0:
            g = np.where(share > 0, 1.0 / (1.0 + np.power(np.where(share > 0, s.gate_bar / np.where(share > 0, share, 1), 1.0), s.gate_exp)), 0.0)
            share = share * g
            tg = share.sum()
            share = share / tg if tg else share
        # per-subnet emission
        enabled_sum = share[s.enabled & el].sum()
        has_dis = (~s.enabled[el]).any()
        eff = np.where(has_dis, np.where(s.enabled & el, share / enabled_sum if enabled_sum else 0.0, 0.0), share)
        tao_em = be_tao * eff
        iss = s.alpha_in + s.alpha_out + s.aresv
        alpha_emission = block_emission(iss)
        price = spot_price(s.quote, s.alpha_in, s.tao)
        # terms
        tao_in = tao_em.copy()
        with np.errstate(divide="ignore", invalid="ignore"):
            alpha_in_t = np.where(price > 0, tao_em / price, 0.0)
        wrt = s.root_tao * s.tao_weight
        root_prop = wrt / (wrt + iss)
        cap = root_prop * alpha_emission
        capped = alpha_in_t > cap
        alpha_in_t = np.where(capped, cap, alpha_in_t)
        tao_in = np.where(capped, alpha_in_t * price, tao_in)
        excess = np.maximum(tao_em - tao_in, 0.0)
        # chain buy on capped
        w1 = PERQUINTILL - s.quote; w2 = s.quote
        with np.errstate(divide="ignore", invalid="ignore"):
            e = np.power(np.where(s.tao + excess > 0, s.tao / (s.tao + excess), 1.0), w2 / w1)
        bought = np.where((excess > 0) & el, s.alpha_in * (1.0 - e), 0.0)
        s.alpha_in = s.alpha_in - bought
        s.alpha_out = s.alpha_out + bought
        s.tao = s.tao + np.where(el, excess, 0.0)
        # inject (float weight update, single-try; reservoirs negligible in projection)
        new_tao = s.tao + np.where(el, tao_in, 0.0)
        new_alpha = s.alpha_in + np.where(el, alpha_in_t, 0.0)
        q1 = (PERQUINTILL - s.quote) * (s.tao * new_alpha)
        q2 = s.quote * (s.alpha_in * new_tao)
        qsum = q1 + q2
        s.quote = np.where((qsum > 0) & el, np.clip(q2 / qsum * PERQUINTILL, 0.01e18, 0.99e18), s.quote)
        s.alpha_in = new_alpha
        s.tao = new_tao
        # alpha_out issuance evolution
        s.alpha_out = s.alpha_out + np.where(el, alpha_emission, 0.0)
        s.alpha_out = s.alpha_out - np.where(el, alpha_emission * s.w_recycle / EMISSION_ONE, 0.0)
        baseline = root_prop * _DEFAULT_VAL_FRAC
        root_share = np.minimum(baseline, s.w_val / EMISSION_ONE)
        root_alpha = np.minimum(alpha_emission * root_share, alpha_emission * s.w_val / EMISSION_ONE)
        root_sell = mp_el.sum() > 1.0
        if not root_sell:
            s.alpha_out = s.alpha_out - np.where(el, root_alpha, 0.0)
        s.pending_server += np.where(el, alpha_emission * s.w_miner / EMISSION_ONE, 0.0)
        # moving price EMA (post-injection spot), mech 1
        spot = spot_price(s.quote, s.alpha_in, s.tao)
        bsc = s.block - (s.first - 1)
        alpha = s.moving_alpha * (bsc / (bsc + s.halving))
        new_mp = alpha * np.minimum(spot, 1.0) + (1.0 - alpha) * np.where(s.mp < 0, 0.0, s.mp)
        s.mp = np.where(s.mech == 1, new_mp, s.mp)
        # epoch withheld-miner recycle
        epoch = (s.block - s.last_epoch) >= s.tempo
        if actors.freeze_miner_burn:
            s.alpha_out = s.alpha_out - np.where(epoch & el, s.pending_server * s.miner_burned, 0.0)
        if miners_sell:
            # Miners sell their emitted alpha on the pool at epoch (alpha in, tao out -> price drops):
            # current dtaostats' other extreme vs holders-hold. Root selling stays on in both.
            sell = np.where(epoch & el & (s.mech == 1), s.pending_server, 0.0)
            w1 = PERQUINTILL - s.quote
            w2 = s.quote
            with np.errstate(divide="ignore", invalid="ignore"):
                e = np.power(np.where(s.alpha_in + sell > 0, s.alpha_in / (s.alpha_in + sell), 1.0), w1 / w2)
            tao_out = np.where(sell > 0, s.tao * (1.0 - e), 0.0)
            s.alpha_out = np.maximum(s.alpha_out - sell, 0.0)   # leaves holders' stake
            s.alpha_in = s.alpha_in + sell                       # enters the pool (swap)
            s.tao = np.maximum(s.tao - tao_out, 1.0)             # tao paid out, price drops
        s.pending_server = np.where(epoch, 0.0, s.pending_server)
        s.last_epoch = np.where(epoch, float(s.block), s.last_epoch)
        s.total_issuance += be_tao
        s.block += 1

    def snapshot(s):
        price = spot_price(s.quote, s.alpha_in, s.tao)
        return {int(s.nu[i]): {"alpha_out": s.alpha_out[i], "alpha_in": s.alpha_in[i],
                "tao": s.tao[i], "spot": price[i], "moving": s.mp[i]} for i in range(len(s.nu))}


def forecast(cs, horizons, actors, miners_sell=False):
    fs = FastState(cs)
    base = fs.snapshot()
    targets = sorted(set(horizons))
    out = {}
    for i in range(targets[-1]):
        fs.step(actors, miners_sell=miners_sell)
        if (i + 1) in targets:
            out[i + 1] = fs.snapshot()
    return base, out


def forecast_scenarios(cs, horizons, actors):
    """Both yield extremes the current dtaostats reports: holders hold vs miners sell their
    emission. Root selling follows the chain's rule in both. -> {'hold':(base,out),
    'miners_sell':(base,out)}."""
    import copy
    return {"hold": forecast(copy.deepcopy(cs), horizons, actors, miners_sell=False),
            "miners_sell": forecast(copy.deepcopy(cs), horizons, actors, miners_sell=True)}


def forecast_from(cs, horizons, actors):
    """CLI entry: both scenarios (hold + miners_sell)."""
    return forecast_scenarios(cs, horizons, actors)
