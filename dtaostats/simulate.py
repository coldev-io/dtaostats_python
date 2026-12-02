"""Forward simulation of the coinbase with no user trading.

Starting from the state at a block, the chain is stepped forward ``step``
blocks at a time for up to 28 days, applying the same per-block flow as
``run_coinbase.rs`` (vectorised over subnets, and over scenarios):

1. TAO block emission split by EMA-price shares, scaled by (1 - MinerBurned)
   and passed through the Hill emission gate (bar recomputed every 360 blocks);
2. per subnet: TAO + alpha injected at the current price (balancer weights
   absorb it, so injection never moves the price), alpha injection capped at
   root_prop * alpha emission, unmatched TAO spent on a chain buy;
3. alpha emission split over burn / recycle / owner / validator / miner and
   gamma shares; root takes min(V, V0*root_prop) off the validator slot;
4. gamma shares are sold on the source pool and the TAO buys-and-burns the
   target subnet's alpha (gamma.rs::mint_gamma_emission_share);
5. moving prices (dereg order + emission shares) follow the spot price.

Nobody trades. Two scenario knobs model the remaining automatic sellers:
miners selling their incentive (``miner_sell``) and root stakers claiming
their basket dividends to TAO (``root_sell``, the fraction claimed and sold).
Unclaimed root dividends stay in the validators' beta baskets: the chain no
longer swaps root alpha automatically (staking/claim_root.rs sells only on claim).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import chain as C
from .model import Subnets

CHECKPOINT_DAYS = (1, 7, 28)


@dataclass(frozen=True)
class Scenario:
    root_sell: float = 0.0     # fraction of root dividends claimed and sold (0..1)
    miner_sell: bool = False


@dataclass
class SimResult:
    price: dict          # day -> spot price per subnet
    yield_factor: dict   # day -> alpha growth factor of a nominator's stake (1.0 = no yield)
    tao_locked: dict     # day -> TAO left in each pool if all holders sold
    chain_buy_tao: np.ndarray   # TAO spent on chain buys over the horizon
    alpha_bought: np.ndarray    # alpha those chain buys took out of the pool
    root_alpha: np.ndarray      # alpha paid to root over the horizon


def run(sn: Subnets, scenarios=(Scenario(),), days: int = 28, step: int = 20,
        checkpoints=CHECKPOINT_DAYS) -> list[SimResult]:
    """Simulate all scenarios at once; returns one SimResult per scenario."""
    k_s = len(scenarios)
    tile = lambda a: np.tile(np.asarray(a, dtype=float), (k_s, 1))
    root_sell = np.array([[float(s.root_sell)] for s in scenarios])
    miner_sell = np.array([[s.miner_sell] for s in scenarios])
    n_blocks = days * C.BLOCKS_PER_DAY
    marks = {d * C.BLOCKS_PER_DAY: d for d in checkpoints if d <= days}

    x, y, w = tile(sn.x), tile(sn.y), tile(sn.w)
    out, prot = tile(sn.alpha_out), tile(sn.protocol)
    tres, ares = tile(sn.tao_reservoir), tile(sn.alpha_reservoir)
    held = tile(sn.staked + sn.protocol + sn.pending)
    mp = tile(sn.moving_price)
    div_stake = tile(sn.dividend_stake)
    growth = np.ones((k_s, sn.n))
    theta = np.full((k_s, 1), sn.gate_bar)
    chain_buy = np.zeros((k_s, sn.n))
    alpha_bought = np.zeros((k_s, sn.n))
    root_paid = np.zeros((k_s, sn.n))

    emit = sn.emit
    enabled = emit & sn.emission_enabled
    miner_burned = np.where(emit, sn.miner_burned, 1.0)
    burn, recycle, owner, validator, miner = sn.split.T
    gamma_frac = np.array([sum(f for _, f in g) for g in sn.gamma])
    gamma_sold, gamma_to = _gamma_routes(sn)
    since_start = (sn.block - (sn.first_emission - 1)).astype(float)
    tao_iss = sn.tao_issuance

    results = [SimResult({}, {}, {}, chain_buy[i], alpha_bought[i], root_paid[i])
               for i in range(k_s)]
    _record(results, 0, x, y, w, held - prot, growth)
    block, done = sn.block, 0
    while done < n_blocks:
        k = min(step, n_blocks - done)
        # -- 1. emission shares (subnet_emissions.rs::get_shares)
        mp_e = np.where(emit, mp, 0.0)
        pre_gate = np.where(emit, C.scale_by_miner_burn(C.price_shares(mp_e), miner_burned), 0.0)
        if (block + k) // C.EMISSION_BAR_UPDATE_INTERVAL > block // C.EMISSION_BAR_UPDATE_INTERVAL:
            bars = np.array([C.emission_gate_bar(row[emit], sn.bar_rank, sn.bar_quantile)
                             for row in pre_gate])[:, None]
            theta = np.where(bars > 0, bars, theta)
        shares = C.redistribute_disabled(C.apply_emission_gate(pre_gate, theta, sn.gate_exponent), enabled)
        root_sell_flag = mp_e.sum(axis=1, keepdims=True) > 1.0   # get_network_root_sell_flag
        tao_emission = C.block_emission_for_issuance(tao_iss) * k * shares

        # -- 2. injection + chain buys (run_coinbase.rs::get_subnet_terms, inject_and_maybe_swap)
        issuance = x + out + ares
        alpha_emission = np.where(emit, C.block_emission_for_issuance(issuance), 0.0) * k
        rp = C.root_proportion(sn.root_tao, sn.tao_weight, issuance)
        tao_in, alpha_in, excess = C.subnet_terms(tao_emission, C.balancer_price(x, y, w),
                                                  alpha_emission, rp)
        bought = np.where(excess > 0, C.alpha_out_for_tao(x, y, w, excess), 0.0)
        x, y = x - bought, y + excess
        prot, out, held = prot + bought, out + bought, held + bought
        chain_buy += excess
        alpha_bought += bought
        x, y, w, tres, ares = _inject(x, y, w, tres + tao_in, ares + alpha_in)

        # -- 3. alpha emission split (run_coinbase.rs::emit_to_subnets)
        out = out + alpha_emission * (1.0 - recycle)
        held = held + alpha_emission * (owner + validator + miner * (1.0 - miner_burned) + gamma_frac)
        root_alpha = alpha_emission * C.root_emission_share(validator, rp)
        out = np.where(root_sell_flag, out, out - root_alpha)     # recycled when root may not sell
        held = np.where(root_sell_flag, held, held - root_alpha)
        root_paid += np.where(root_sell_flag, root_alpha, 0.0)
        val_alpha = alpha_emission * validator - root_alpha
        growth *= 1.0 + val_alpha * (1.0 - sn.validator_take) / np.maximum(div_stake, 1e-9)
        div_stake = div_stake + val_alpha

        # -- 4. automatic sellers: miners, root claims, gamma conversion
        sell = np.where(miner_sell, alpha_emission * miner * (1.0 - miner_burned), 0.0) \
            + np.where(root_sell_flag, root_alpha * root_sell, 0.0)
        x, y, out, held = _sell(x, y, w, out, held, sell, sn.fee)
        if gamma_to is not None:
            x, y, out, held = _gamma(x, y, w, out, held, alpha_emission * gamma_frac * gamma_sold,
                                     gamma_to, sn.fee)

        # -- 5. moving prices after the coinbase (block_step.rs::update_moving_prices)
        since_start += k
        mp = C.update_moving_price(mp, C.balancer_price(x, y, w), since_start,
                                   sn.halving_blocks, sn.moving_alpha, steps=k)
        tao_iss += C.block_emission_for_issuance(tao_iss) * k
        block += k
        done += k
        for mark in [m for m in marks if done - k < m <= done]:
            _record(results, marks[mark], x, y, w, held - prot, growth)
    return results


def _record(results, day, x, y, w, sellable, growth):
    price = C.balancer_price(x, y, w)
    locked = C.tao_left_after_selling(x, y, w, sellable)
    for i, r in enumerate(results):
        r.price[day], r.yield_factor[day], r.tao_locked[day] = price[i], growth[i].copy(), locked[i]


def _inject(x, y, w, tao, alpha):
    """swap impls.rs::adjust_protocol_liquidity: add what keeps weights in range, park the rest."""
    w_both = C.weight_after_liquidity(x, y, w, alpha, tao)
    bad = np.isnan(w_both)
    if not bad.any():
        return x + alpha, y + tao, w_both, tao * 0.0, alpha * 0.0
    w_alpha = C.weight_after_liquidity(x, y, w, alpha, 0.0)
    w_tao = C.weight_after_liquidity(x, y, w, 0.0, tao)
    a_only = bad & ~np.isnan(w_alpha)
    t_only = bad & np.isnan(w_alpha) & ~np.isnan(w_tao)
    add_t = np.where(~bad | t_only, tao, 0.0)
    add_a = np.where(~bad | a_only, alpha, 0.0)
    new_w = np.where(~bad, w_both, np.where(a_only, w_alpha, np.where(t_only, w_tao, w)))
    return x + add_a, y + add_t, new_w, tao - add_t, alpha - add_a


def _sell(x, y, w, out, held, alpha, fee):
    """Holders selling `alpha` (stake_utils.rs::swap_alpha_for_tao: alpha moves from out to in).

    The swap fee is paid in alpha to the block author and stays outstanding.
    """
    net = alpha * (1.0 - fee)
    dy = np.where(net > 0, C.tao_out_for_alpha(x, y, w, net), 0.0)
    return x + net, y - dy, out - net, held - net


def _gamma_routes(sn: Subnets):
    """Gamma conversion routes as arrays.

    Returns (sold, to): sold[i] = fraction of subnet i's gamma alpha that has a
    mintable target (GammaEnabled and target SubnetGammaEnabled); to[i, j] = share
    of the TAO from selling it that goes to target j. (zeros, None) without routes.
    """
    sold = np.zeros(sn.n)
    to = np.zeros((sn.n, sn.n))
    if sn.gamma_global:
        idx = {int(n): i for i, n in enumerate(sn.netuid)}
        for i, shares in enumerate(sn.gamma):
            total = sum(f for _, f in shares)
            for target, f in shares:
                j = idx.get(int(target))
                if j is not None and sn.gamma_enabled[j] and total > 0:
                    sold[i] += f / total
                    to[i, j] += f / total
    nz = sold > 0
    if not nz.any():
        return sold, None
    to[nz] /= sold[nz, None]
    return sold, to


def _gamma(x, y, w, out, held, alpha, to, fee):
    """gamma.rs::mint_gamma_emission_share for all routes of a step at once:
    sell each source's gamma alpha, buy-and-burn alpha of the targets with the TAO."""
    net = alpha * (1.0 - fee)
    dy = np.where(net > 0, C.tao_out_for_alpha(x, y, w, net), 0.0)
    x, y, out, held = x + net, y - dy, out - net, held - net
    tao = (dy @ to) * (1.0 - fee)
    dx = np.where(tao > 0, C.alpha_out_for_tao(x, y, w, tao), 0.0)
    # bought alpha leaves the pool and is burned: outstanding but not held
    return x - dx, y + tao, out + dx, held
