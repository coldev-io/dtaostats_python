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

Root dividends follow the chain's timing. They accrue in PendingRootAlphaDivs
until the subnet's epoch (every ``tempo`` blocks after LastEpochBlock); the
epoch stakes the validator's take to the validator and queues the rest in
PendingBasketDeposits, split over validators like the last epoch's credits;
the basket flush deposits one validator's whole queue per block, round-robin
(basket_flush.rs), so each queue is visited once per ``validators + 1``
blocks. A deposit is refused, and the queue kept, when its credits are priced
more than 2 % off the subnets' fast price EMAs (half-life 600 blocks) or when
the validator's basket holds subnets outside that band worth more than 0.1 % of
its value (ensure_basket_dividend_price_impact). So a falling subnet holds back
the root dividends of every basket that owns it until the EMAs catch up. Only
what reaches a basket can be claimed and sold.

Validators stay active: dividends keep going to the stake that earned them at
the last epoch. Empty blocks carry no set_weights, so a literal replay would
drop every validator after ActivityCutoff; "no trading" is not "no validators".
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import chain as C
from .model import Subnets

@dataclass(frozen=True)
class Scenario:
    root_sell: float = 0.0     # fraction of root dividends claimed and sold (0..1)
    miner_sell: bool = False   # miners sell the incentive staked on their own hotkeys


@dataclass
class SimResult:
    price: dict          # horizon (blocks) -> spot price per subnet
    yield_factor: dict   # horizon -> alpha growth factor of a nominator's stake (1.0 = no yield)
    tao_locked: dict     # horizon -> TAO left in each pool if all holders sold
    chain_buy_tao: np.ndarray   # TAO spent on chain buys over the horizon
    alpha_bought: np.ndarray    # alpha those chain buys took out of the pool
    root_alpha: np.ndarray      # alpha paid to root over the horizon


def run(sn: Subnets, scenarios=(Scenario(),), horizons=(C.BLOCKS_PER_DAY,),
        step: int = 20) -> list[SimResult]:
    """Simulate all scenarios at once up to the longest horizon (blocks); returns one
    SimResult per scenario with the state at every horizon (and at 0). A horizon that
    falls inside a step is recorded at the end of that step."""
    k_s = len(scenarios)
    tile = lambda a: np.tile(np.asarray(a, dtype=float), (k_s, 1))
    root_sell = np.array([[float(s.root_sell)] for s in scenarios])
    miner_sell = np.array([[s.miner_sell] for s in scenarios])
    n_blocks = max(horizons)
    marks = {int(b): int(b) for b in horizons}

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
    # root dividend pipeline: accrued -> (epoch) queued -> (basket flush) claimable
    pend_root = tile(sn.pending_root)
    queue = np.tile(sn.basket_queue, (k_s, 1, 1))          # (scenario, hotkey, subnet)
    holdings = np.tile(sn.basket_alpha, (k_s, 1, 1))
    partial_sell = bool(((root_sell > 0) & (root_sell < 1)).any())
    flush_share = min(1.0, step / float(sn.basket_queue.shape[0] + 1))
    fast = tile(sn.fast_price)
    pend_miner = np.zeros((k_s, sn.n))      # miner incentive earned since the last epoch
    tempo = np.where(sn.tempo > 0, sn.tempo, 0)
    next_epoch = np.where(tempo > 0, np.maximum(sn.last_epoch + tempo, sn.block + 1),
                          np.iinfo(np.int64).max)

    emit = sn.emit
    enabled = emit & sn.emission_enabled
    miner_burned = np.where(emit, sn.miner_burned, 1.0)
    burn, recycle, owner, validator, miner = sn.split.T
    # epoch with no miner incentive: validators get the miner slot too (drain_pending)
    validator = np.where(sn.no_incentive, validator + miner, validator)
    miner = np.where(sn.no_incentive, 0.0, miner)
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
        pend_root += np.where(root_sell_flag, root_alpha, 0.0)
        val_alpha = alpha_emission * validator - root_alpha
        growth *= 1.0 + val_alpha * (1.0 - sn.validator_take) / np.maximum(div_stake, 1e-9)
        # stake of the dividend earners also grows by the take on root dividends (staked to
        # the validators) and, when the owner hotkey validates, by the owner cut; neither
        # raises the value of a share, both dilute later dividends
        root_take = np.where(root_sell_flag, root_alpha, 0.0) * sn.root_take
        div_stake = div_stake + val_alpha + root_take + np.where(sn.owner_earns, alpha_emission * owner, 0.0)
        pend_miner += alpha_emission * miner * (1.0 - miner_burned)

        # -- epochs (run_coinbase.rs::drain_pending) queue root dividends net of take;
        #    the take stays staked on the validator (still held, never sold here)
        due = next_epoch <= block + k
        miner_paid = np.where(due, pend_miner, 0.0)       # incentive paid at this epoch
        pend_miner = np.where(due, 0.0, pend_miner)
        if due.any():
            credit = np.where(due, pend_root * (1.0 - sn.root_take), 0.0)
            queue = queue + credit[:, None, :] * sn.basket_split
            pend_root = np.where(due, 0.0, pend_root)
            next_epoch = np.where(due, next_epoch + tempo * ((block + k - next_epoch) // np.maximum(tempo, 1) + 1),
                                  next_epoch)
        # -- basket flush (basket_flush.rs::flush_pending_basket_deposits_block)
        admit = C.basket_admits(fast, C.balancer_price(x, y, w), queue, holdings, sn.basket_root)
        moved = queue * np.where(admit, flush_share * k / step, 0.0)[..., None]
        queue = queue - moved
        if partial_sell:   # only a partly claimed dividend stays in the basket and grows it
            holdings = holdings + moved * (1.0 - root_sell)[..., None]
        flushed = moved.sum(axis=1)

        # -- 4. automatic sellers: miners, root claims, gamma conversion
        sell = np.where(miner_sell, miner_paid * sn.miner_own, 0.0) + flushed * root_sell
        x, y, out, held = _sell(x, y, w, out, held, sell, sn.fee)
        if gamma_to is not None:
            x, y, out, held = _gamma(x, y, w, out, held, alpha_emission * gamma_frac * gamma_sold,
                                     gamma_to, sn.fee)

        # -- 5. moving prices after the coinbase (block_step.rs::update_moving_prices)
        since_start += k
        spot = C.balancer_price(x, y, w)
        mp = C.update_moving_price(mp, spot, since_start, sn.halving_blocks, sn.moving_alpha, steps=k)
        fast = C.update_fast_price(fast, spot, steps=k)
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
