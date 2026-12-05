"""Forward (no-trading) forecast engine: advance the coinbase block by block over a horizon.
Each step is the verified per-block emission + injection + moving-price update; the multi-block
accumulation is the no-trading counterfactual the owner asked for. Actors (actors.py) keep the
non-trading behaviours alive so the projection does not degenerate into a void."""
from __future__ import annotations
from .fixed import block_emission_for_issuance
from .balancer import current_alpha_price, adjust_protocol_liquidity, buy_alpha_for_tao
from . import shares as SH, terms as TT
from .moving import new_moving_price
from .actors import Actors

EMISSION_ONE = (1 << 64) - 1                      # u64::MAX  (emission weight 1.0)
U64_MAX = (1 << 64) - 1
_DEFAULT_OWNER = 11796 * EMISSION_ONE // 65535     # scale_u16_fraction(InitialSubnetOwnerCut=11796)
_DEFAULT_VAL = (EMISSION_ONE - _DEFAULT_OWNER) // 2
_DEFAULT_VAL_FRAC = (_DEFAULT_VAL << 32) // EMISSION_ONE    # emission_weight_to_fixed (U96F32)


def _mpf(s):
    if s.mechanism != 1:
        return 1 << 64
    return 0 if s.moving_price < 0 else (s.moving_price << 32)


def step(cs, actors: Actors, record=None):
    emit = [s for s in cs.subnets.values() if s.eligible]
    moving = {s.netuid: _mpf(s) for s in emit}
    burned = {s.netuid: (s.miner_burned << 32) for s in emit}
    enabled = {s.netuid: s.enabled for s in emit}
    be = block_emission_for_issuance(cs.total_issuance)
    pre = SH.scale_by_miner_burn(SH.price_ema_shares(moving), burned)
    if cs.block % 360 == 0 or cs.gate_bar <= 0:
        cs.gate_bar = SH.recompute_bar(pre, cs.bar_rank)
    shares = SH.apply_gate(pre, cs.gate_bar, cs.gate_exp)
    tao_em = SH.subnet_block_emissions(shares, enabled, be)
    root_sell = sum(moving.values()) > (1 << 64)
    tw_u96 = (cs.tao_weight << 32) // U64_MAX
    roottao_u96 = cs.root_tao << 32

    for s in emit:
        iss = s.alpha_issuance()
        alpha_out_i = block_emission_for_issuance(iss)
        price = current_alpha_price(s.mechanism, s.quote_weight, s.alpha_in, s.tao)
        t = TT.subnet_terms(tao_em[s.netuid], alpha_out_i, price, cs.root_tao, cs.tao_weight, iss)
        # --- chain-buy (excess TAO -> protocol alpha) on capped subnets
        if t["excess_rao"] > 0:
            bought = buy_alpha_for_tao(s.quote_weight, s.alpha_in, s.tao, t["excess_rao"])
            s.alpha_in -= bought
            s.alpha_out += bought
            s.tao += t["excess_rao"]
        # --- inject liquidity (balancer weight update + reservoir fallback)
        pa_tao, pa_alpha, newq, rtao, ralpha = adjust_protocol_liquidity(
            s.quote_weight, s.alpha_in, s.tao, s.tao_reservoir, s.alpha_reservoir,
            t["tao_in_rao"], t["alpha_in_rao"])
        s.quote_weight = newq
        s.tao_reservoir, s.alpha_reservoir = rtao, ralpha
        s.alpha_in += pa_alpha
        s.tao += pa_tao
        if record is not None:
            # SubnetTaoInEmission = price_active_tao, SubnetAlphaInEmission = price_active_alpha
            record[s.netuid] = {"tao_in": pa_tao, "alpha_in": pa_alpha,
                                "alpha_out": t["alpha_out_rao"], "excess": t["excess_rao"]}
        # --- alpha_out mint + per-block recycles (issuance evolution)
        s.alpha_out += alpha_out_i
        _bw, rw, _ow, vw, mw = s.emission_weights
        s.alpha_out -= alpha_out_i * rw // EMISSION_ONE                  # recycle slot
        aou_u96 = alpha_out_i << 32
        wrt = (roottao_u96 * tw_u96) >> 32
        base_rp = ((wrt << 32) // (wrt + (iss << 32))) if (wrt + (iss << 32)) else 0
        baseline = (base_rp * _DEFAULT_VAL_FRAC) >> 32
        val_frac = (vw << 32) // EMISSION_ONE
        root_share = min(baseline, val_frac)
        total_val = (aou_u96 * val_frac) >> 32
        root_alpha = min((aou_u96 * root_share) >> 32, total_val) >> 32
        if not root_sell:
            s.alpha_out -= root_alpha                                   # recycled when not selling
        s.pending_server += alpha_out_i * mw // EMISSION_ONE
        # --- moving price from post-injection spot
        if s.mechanism == 1:
            spot = current_alpha_price(1, s.quote_weight, s.alpha_in, s.tao)
            s.moving_price = new_moving_price(cs.block, (s.first_emission or cs.block),
                                              s.halving, cs.moving_alpha, s.moving_price, spot)
        # --- epoch: withheld-miner recycle (frozen MinerBurned actor), reset pending
        if cs.block - s.last_epoch_block >= s.tempo:
            s.last_epoch_block = cs.block
            if actors.freeze_miner_burn and s.miner_burned > 0:
                s.alpha_out -= (s.pending_server * s.miner_burned) >> 32
            s.pending_server = 0

    cs.total_issuance += be
    cs.block += 1


def _metrics(s):
    price = current_alpha_price(s.mechanism, s.quote_weight, s.alpha_in, s.tao)
    return {"netuid": s.netuid, "alpha_out": s.alpha_out, "alpha_in": s.alpha_in, "tao": s.tao,
            "moving_price": s.moving_price, "spot_u64f64": price,
            "spot": price / 2**64, "moving": (s.moving_price / 2**32) if s.moving_price >= 0 else 0.0}


def forecast(cs, horizons, actors: Actors):
    """Advance up to max(horizons) blocks; return {horizon_blocks: {netuid: metrics}} and the
    baseline metrics at block 0."""
    base = {nu: _metrics(s) for nu, s in cs.subnets.items()}
    targets = sorted(set(horizons))
    out = {}
    for i in range(targets[-1]):
        step(cs, actors)
        if (i + 1) in targets:
            out[i + 1] = {nu: _metrics(s) for nu, s in cs.subnets.items()}
    return base, out
