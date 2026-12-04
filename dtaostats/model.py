"""Block-by-block simulation of subnet economics, following the runtime (spec 498).

The model reproduces what `block_step` does when nobody trades:

  per block      emission shares from moving prices (miner-burn reweight, emission
                 gate) -> TAO per subnet -> alpha injection capped by root proportion,
                 excess TAO buys alpha for the protocol (chain buy) -> liquidity
                 injection that keeps the price (balancer weights, reservoirs) ->
                 alpha emission split by the subnet's weight vector -> moving prices.
  per epoch      pending validator / miner / owner alpha become stake; root dividends
                 (net of validator take) are claimed and sold for root TAO, to the
                 configured extent; gamma shares are sold and the target alpha bought
                 and burned.

References are to pallets/subtensor/src unless noted. All amounts are in TAO / alpha
(not rao); arrays are indexed by position in `Sim.netuids`.
"""
import logging
import math
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

RAO = 1e9
U64_MAX = (1 << 64) - 1
SUPPLY = 21_000_000.0                 # TotalSupply, TAO and alpha alike
BAR_INTERVAL = 360                    # EMISSION_BAR_UPDATE_INTERVAL
FAST_EMA_RATE = math.log(2) / 600     # BASKET_FAST_EMA_HALF_LIFE_BLOCKS
GAMMA_SLIPPAGE = 0.02                 # GAMMA_EMISSION_MAX_SLIPPAGE_BPS = 200
MIN_WEIGHT = 0.01                     # balancer weights stay in [0.01, 0.99]
GATE_POW_MAX = 2.0 ** 31              # safe_pow saturates at i32::MAX (I32F32)
DEFAULT_VALIDATOR = ((U64_MAX - 11796 * U64_MAX // 65535) // 2) / U64_MAX  # V0, ~0.41


@dataclass
class Assumptions:
    """Behaviour of actors the chain does not decide by itself."""
    root_claim: float = 1.0       # share of root dividends (net of take) claimed and sold
    root_take: float = 0.18       # validator take on root dividends (staked, never sold)
    miners_sell: bool = False     # miners sell their incentive at each epoch


def block_emission(issuance: np.ndarray) -> np.ndarray:
    """get_block_emission_for_issuance (coinbase/block_emission.rs), vectorised, in units."""
    issuance = np.asarray(issuance, dtype=float)
    frac = np.clip(issuance / SUPPLY, 0, 1)
    with np.errstate(divide='ignore'):
        k = np.floor(np.log2(1.0 / (1.0 - frac)))
    out = np.where(frac < 1, 2.0 ** -np.minimum(k, 64), 0.0)
    return np.floor(out * RAO) / RAO


def rao_floor(v):
    """Amounts are whole rao on chain (tou64 truncates)."""
    return np.floor(np.asarray(v) * RAO + 1e-6) / RAO


class Sim:
    """Mutable chain state for the subnets plus the step function."""

    def __init__(self, snap, assumptions: Assumptions = Assumptions()):
        g = snap.globals
        self.a = assumptions
        self.block = snap.block
        self.total_issuance = g['total_issuance'] / RAO
        self.moving_alpha = g['moving_alpha']
        self.tao_weight = g['tao_weight']
        self.gate_bar = g['gate_bar']
        self.gate_rank = g['gate_rank']
        self.gate_quantile = g['gate_quantile']
        self.gate_exponent = g['gate_exponent']
        self.root_tao = snap.subnets[0]['tao_in'] / RAO

        subs = [s for n, s in sorted(snap.subnets.items()) if n != 0 and s['added']]
        self.netuids = np.array([s['netuid'] for s in subs])
        col = lambda k, scale=1.0: np.array([float(s[k] if s[k] is not None else np.nan) for s in subs]) / scale
        self.x = col('alpha_in', RAO)                  # SubnetAlphaIn
        self.y = col('tao_in', RAO)                    # SubnetTAO
        self.w2 = col('balancer_quote')                # TAO weight of the balancer pool
        self.res_tao = col('reservoir_tao', RAO)
        self.res_alpha = col('reservoir_alpha', RAO)
        self.alpha_out = col('alpha_out', RAO)
        self.protocol = col('alpha_protocol', RAO)
        self.staked = col('alpha_staked', RAO)
        self.burned = col('alpha_burned', RAO)         # AlphaAssets::AlphaBurned
        self.moving_price = col('moving_price')
        self.dynamic = np.array([s['mechanism'] == 1 for s in subs])
        self.fast_price = col('fast_price')            # nan: not seeded yet
        self.ema_halving = col('ema_halving')
        self.first_emission = col('first_emission')    # nan: not started
        self.tempo = col('tempo')
        self.last_epoch = col('last_epoch')
        self.miner_burned = np.clip(col('miner_burned'), 0, 1)
        self.recycle_withheld = np.array([bool(s.get('recycle_withheld')) for s in subs])  # RecycleOrBurn
        self.has_incentive = np.array([s.get('has_incentive', True) for s in subs])
        self.pending_epoch_at = np.array([float(s.get('pending_epoch_at', 0)) for s in subs])  # PendingEpochAt
        self.fee = col('fee_rate') / 65535                 # FeeRate
        self.eligible = np.array([s['first_emission'] is not None and s['subtoken_enabled']
                                  and s['registration_allowed'] for s in subs])
        self.enabled = np.array([s['emission_enabled'] for s in subs])
        w = np.array([(s['emission_weights'] + [0] * 5)[:5] for s in subs], dtype=float) / U64_MAX
        self.w_burn, self.w_recycle, self.w_owner, self.w_validator, self.w_miner = w.T
        self.gamma = [[(t, sh / U64_MAX) for t, sh in s['gamma_shares']] for s in subs]
        self.w_gamma = np.array([sum(sh for _, sh in gs) for gs in self.gamma])
        self.pending = {k: col('pending_' + k, RAO) for k in ('server', 'validator', 'root', 'owner', 'gamma')}
        self.unconverted_gamma = {(i, int(t)): v / RAO for i, s in enumerate(subs)
                                  for t, v in (s.get('unconverted_gamma') or {}).items()}  # UnconvertedGammaEmission
        self.index = {int(n): i for i, n in enumerate(self.netuids)}
        # Growth of one alpha staked with an average validator (validator dividends only).
        self.stake_growth = np.ones(len(subs))
        self.sold_root = np.zeros(len(subs))           # alpha sold by root claims (cumulative)

    # --- pool -------------------------------------------------------------------

    def price(self, i=slice(None)):
        """current_alpha_price: (w1/w2) * SubnetTAO / SubnetAlphaIn (swap/src/pallet/impls.rs:22)."""
        x, y, w2 = self.x[i], self.y[i], self.w2[i]
        p = np.where(x > 0, (1 - w2) / w2 * y / x, 0.0)
        return np.where(self.dynamic[i], p, 1.0)

    def buy(self, i, tao, fee=0.0):
        """Swap `tao` for alpha; returns alpha out (swap_step.rs). The fee is taken from the
        input and goes to the block author, not the pool; protocol actions pay none."""
        tao = tao * (1 - fee)
        x, y, w2 = self.x[i], self.y[i], self.w2[i]
        out = x * (1 - (y / (y + tao)) ** (w2 / (1 - w2)))
        self.x[i] = x - out
        self.y[i] = y + tao
        return out

    def sell(self, i, alpha, fee=0.0):
        """Swap `alpha` for TAO; returns TAO out. Fee as in `buy`."""
        alpha = alpha * (1 - fee)
        x, y, w2 = self.x[i], self.y[i], self.w2[i]
        out = y * (1 - (x / (x + alpha)) ** ((1 - w2) / w2))
        self.x[i] = x + alpha
        self.y[i] = y - out
        return out

    def _add_liquidity(self, tao, alpha, active):
        """adjust_protocol_liquidity (swap/src/pallet/impls.rs:99) for the subnets in
        `active` (those emitted to): add what keeps the weights in range, park the rest
        in the reservoirs. The price does not move."""
        pend_t = np.where(active, self.res_tao + tao, self.res_tao)
        pend_a = np.where(active, self.res_alpha + alpha, self.res_alpha)
        x, y, w2 = self.x, self.y, self.w2
        chosen_t, chosen_a, new_w2 = np.zeros_like(x), np.zeros_like(x), w2.copy()
        done = ~active | ~self.dynamic | (x <= 0)
        for dt, da in ((pend_t, pend_a), (0 * pend_t, pend_a), (pend_t, 0 * pend_a)):
            q1 = (1 - w2) * y * (x + da)
            q2 = w2 * x * (y + dt)
            cand = np.where(q1 + q2 > 0, q2 / (q1 + q2), 0.5)
            ok = ~done & (cand >= MIN_WEIGHT) & (cand <= 1 - MIN_WEIGHT)
            chosen_t = np.where(ok, dt, chosen_t)
            chosen_a = np.where(ok, da, chosen_a)
            new_w2 = np.where(ok, cand, new_w2)
            done |= ok
        self.res_tao, self.res_alpha = pend_t - chosen_t, pend_a - chosen_a
        self.w2 = new_w2
        self.x += chosen_a
        self.y += chosen_t
        return chosen_t, chosen_a

    # --- emission ---------------------------------------------------------------

    def alpha_issuance(self):
        """get_alpha_issuance: SubnetAlphaIn + SubnetAlphaOut + alpha reservoir."""
        return self.x + self.alpha_out + self.res_alpha

    def _alpha_emission(self):
        """block_emission(alpha issuance), recomputed only when an issuance leaves its
        halving band [S(1 - 2^-k), S(1 - 2^-(k+1)))."""
        issuance = self.alpha_issuance()
        cached = getattr(self, '_alpha_em', None)
        if cached is None or ((issuance >= self._band_hi) | (issuance < self._band_lo)).any():
            k = np.floor(np.log2(1.0 / (1.0 - np.clip(issuance / SUPPLY, 0, 1 - 1e-12))))
            self._alpha_em = block_emission(issuance)
            self._band_lo = SUPPLY * (1 - 2.0 ** -k)
            self._band_hi = SUPPLY * (1 - 2.0 ** -(k + 1))
        return self._alpha_em

    def root_proportion(self):
        weighted = self.root_tao * self.tao_weight
        total = weighted + self.alpha_issuance()
        return np.where(total > 0, weighted / np.where(total > 0, total, 1), 0.0)

    def _shares(self):
        """get_shares (coinbase/subnet_emissions.rs:354): moving-price shares, miner-burn
        reweight, emission gate; zero for subnets that do not qualify."""
        emit = self.eligible
        p = np.where(emit & self.dynamic, self.moving_price, np.where(emit, 1.0, 0.0))
        total = p.sum()
        s = p / total if total > 0 else p
        w = s * (1 - self.miner_burned)
        if w.sum() > 0:
            s = w / w.sum()
        if self.gate_bar > 0:
            ratio = np.where(s > 0, self.gate_bar / s, 0)
            gated = s / (1 + np.minimum(ratio ** self.gate_exponent, GATE_POW_MAX))
            if gated.sum() > 0:
                s = gated / gated.sum()
        if not self.enabled[emit].all():
            s = np.where(self.enabled, s, 0)
            s = s / s.sum() if s.sum() > 0 else s
        return s

    def _update_gate_bar(self, shares):
        """maybe_update_emission_gate_bar: theta from the shares before the gate."""
        positive = np.sort(shares[shares > 0])[::-1]
        if not len(positive):
            return
        if self.gate_rank > 0:
            theta = positive[min(self.gate_rank, len(positive)) - 1]
        else:
            cum = np.cumsum(positive)
            theta = positive[min(np.searchsorted(cum, self.gate_quantile), len(positive) - 1)]
        if theta > 0:
            self.gate_bar = float(theta)

    def _pregate_shares(self):
        p = np.where(self.eligible & self.dynamic, self.moving_price, np.where(self.eligible, 1.0, 0.0))
        s = p / p.sum() if p.sum() > 0 else p
        w = s * (1 - self.miner_burned)
        return w / w.sum() if w.sum() > 0 else s

    def step(self, n: int = 1):
        """Advance n blocks. n=1 follows the runtime exactly (up to float rounding);
        n>1 applies one block's flows n times and lets prices settle once.
        Call under np.errstate(all='ignore'): empty pools divide by zero on purpose."""
        block = self.block + 1
        last = self.block + n
        # The bar is recomputed at multiples of 360, before the gate (subnet_emissions.rs:399).
        if self.gate_bar <= 0 or (last // BAR_INTERVAL) > (self.block // BAR_INTERVAL):
            self._update_gate_bar(self._pregate_shares())
        shares = self._shares()
        emitting = shares > 0
        tao_block = float(block_emission(self.total_issuance))
        # get_network_root_sell_flag: get_moving_alpha_price is 1 for stable subnets.
        root_sell = np.where(self.dynamic, self.moving_price, 1.0)[self.eligible].sum() > 1.0

        # get_subnet_terms (run_coinbase.rs:233), per block in whole rao, then times n.
        alpha_emission = self._alpha_emission()
        tao_emission = tao_block * shares
        price = self.price()
        alpha_in = np.where(price > 0, tao_emission / price, 0)
        cap = self.root_proportion() * alpha_emission
        capped = alpha_in > cap
        alpha_in = np.where(capped, cap, alpha_in)
        tao_in = np.where(capped, cap * price, tao_emission)
        excess = np.where(emitting, rao_floor(tao_emission - tao_in), 0) * n
        alpha_in = np.where(emitting, rao_floor(alpha_in), 0) * n
        tao_in = np.where(emitting, rao_floor(tao_in), 0) * n
        alpha_emission = alpha_emission * n

        # inject_and_maybe_swap (run_coinbase.rs:94): chain buy, then liquidity.
        buying = excess > 0
        if buying.any():
            idx = np.nonzero(buying)[0]
            bought = self.buy(idx, excess[idx])
            self.protocol[idx] += bought
            self.alpha_out[idx] += bought
        active_tao, active_alpha = self._add_liquidity(tao_in, alpha_in, self.eligible)
        self.total_issuance += tao_block * n
        # What the runtime records as SubnetTaoInEmission etc. (for verification).
        self.last_terms = {'tao_in': active_tao, 'alpha_in': active_alpha, 'excess': excess,
                           'alpha_out': np.where(self.eligible, alpha_emission, 0.0)}

        # Alpha for participants (run_coinbase.rs:313): mint, then split.
        a = np.where(self.eligible, alpha_emission, 0)
        self.alpha_out += a
        self.burned += a * self.w_burn
        self.alpha_out -= a * self.w_recycle
        root_share = np.minimum(DEFAULT_VALIDATOR * self.root_proportion(), self.w_validator)  # get_root_emission_share
        root_alpha = np.minimum(a * root_share, a * self.w_validator)
        self.pending['owner'] += a * self.w_owner
        self.pending['validator'] += a * self.w_validator - root_alpha
        self.pending['server'] += a * self.w_miner
        self.pending['gamma'] += a * self.w_gamma
        if root_sell:
            self.pending['root'] += root_alpha
        else:
            self.alpha_out -= root_alpha

        # Epochs: next = LastEpochBlock + tempo (run_coinbase.rs:1290).
        # Also owner-triggered epochs (PendingEpochAt); the slot then restarts there.
        triggered = (self.pending_epoch_at > 0) & (self.pending_epoch_at <= last)
        due = np.nonzero(((self.last_epoch + self.tempo <= last) | triggered) & (self.tempo > 0))[0]
        if len(due):
            self._epoch(due)
            self.last_epoch[due] = np.where(triggered[due], self.pending_epoch_at[due],
                                            self.last_epoch[due] + self.tempo[due] * np.maximum(
                                                1, (last - self.last_epoch[due]) // self.tempo[due]))
            self.pending_epoch_at[due] = 0

        # update_moving_prices (block_step.rs:55), after the coinbase.
        spot = self.price()
        started = ~np.isnan(self.first_emission)
        # alpha ramps up with blocks since first emission; over a multi-block step use
        # the step's midpoint (exact for n=1).
        b = np.where(started, last - (n - 1) / 2 - (self.first_emission - 1), 0)
        alpha = self.moving_alpha * b / (b + self.ema_halving)
        keep = (1 - alpha) ** n
        target = np.minimum(spot, 1.0)
        self.moving_price = np.where(started & self.dynamic,
                                     target + (self.moving_price - target) * keep, self.moving_price)
        self.fast_price = np.where(np.isnan(self.fast_price), spot,
                                   spot + (self.fast_price - spot) * (1 - FAST_EMA_RATE) ** n)
        self.block = last

    def _epoch(self, i):
        """drain_pending + distribute_emission + mint_gamma_emission for the subnets at
        indices i (an array: every subnet whose epoch is due)."""
        p = self.pending
        server, validator, root, owner = (p[k][i].copy() for k in ('server', 'validator', 'root', 'owner'))
        for k in ('server', 'validator', 'root', 'owner'):
            p[k][i] = 0.0
        # Without miner incentive the validators get the miner share too (run_coinbase.rs:1057).
        no_incentive = ~self.has_incentive[i]
        validator = validator + np.where(no_incentive, server, 0.0)
        server = np.where(no_incentive, 0.0, server)
        # Validator dividends become stake; an average staker's stake grows with them.
        staked = self.staked[i]
        self.stake_growth[i] *= np.where(staked > 0, 1 + validator / np.where(staked > 0, staked, 1), 1)
        self.staked[i] += validator + owner
        # Miner incentive: the owner-withheld part is burned or recycled (RecycleOrBurn).
        withheld = server * self.miner_burned[i]
        recycle = self.recycle_withheld[i]
        self.burned[i] += np.where(recycle, 0.0, withheld)
        self.alpha_out[i] -= np.where(recycle, withheld, 0.0)
        paid = server - withheld
        has_pool = self.x[i] > 0
        if self.a.miners_sell:
            sell = has_pool & (paid > 0)
            self.sell(i[sell], paid[sell])
            self.alpha_out[i[sell]] -= paid[sell]
            self.staked[i[~sell]] += paid[~sell]
        else:
            self.staked[i] += paid
        # Root dividends: the take is staked; the rest goes to beta baskets and is
        # sold for root TAO when stakers claim (claim_root).
        take = root * self.a.root_take
        claimed = np.where(has_pool, (root - take) * self.a.root_claim, 0.0)
        self.staked[i] += root - claimed
        sell = claimed > 0
        if sell.any():
            self.root_tao += float(self.sell(i[sell], claimed[sell]).sum())
            self.alpha_out[i[sell]] -= claimed[sell]
            self.sold_root[i[sell]] += claimed[sell]
        for j in i[self.w_gamma[i] > 0]:   # retried every epoch, also with nothing new pending
            self._gamma(j)

    def _gamma(self, i):
        """mint_gamma_emission (subnets/gamma.rs:330): sell the source's alpha down to its
        floor price, buy the target's alpha up to its ceiling and burn it."""
        pending = self.pending['gamma'][i]
        total = sum(sh for _, sh in self.gamma[i])
        if total <= 0:
            return
        self.pending['gamma'][i] = 0.0
        for target, share in self.gamma[i]:
            key = (i, target)
            # Allotted now plus what earlier epochs could not convert.
            self.unconverted_gamma[key] = self.unconverted_gamma.get(key, 0.0) + pending * share / total
            j = self.index.get(target)
            if j is None or self.x[i] <= 0 or self.x[j] <= 0:
                continue
            if np.isnan(self.fast_price[i]) or np.isnan(self.fast_price[j]):
                continue                                # no price anchor yet: conversion fails
            spot_i, spot_j = self.price(i), self.price(j)
            floor = (1 - GAMMA_SLIPPAGE) * max(self.fast_price[i], spot_i)
            ceiling = (1 + GAMMA_SLIPPAGE) * min(self.fast_price[j], spot_j)
            r_i = (1 - self.w2[i]) / self.w2[i]
            # Largest sale that keeps the source price at or above the floor.
            x_floor = (r_i * self.y[i] * self.x[i] ** r_i / floor) ** (1 / (r_i + 1)) if floor > 0 else self.x[i]
            # Room under the target's ceiling, in TAO, then in source alpha at spot.
            r_j = (1 - self.w2[j]) / self.w2[j]
            y_ceiling = (ceiling * self.x[j] * self.y[j] ** (1 / r_j) / r_j) ** (r_j / (r_j + 1))
            room = max(0.0, y_ceiling - self.y[j]) / spot_i if spot_i > 0 else 0.0
            alpha = min(self.unconverted_gamma[key], max(0.0, x_floor - self.x[i]), room)
            if alpha <= 0:
                continue
            tao = self.sell(i, alpha, self.fee[i])
            self.alpha_out[i] -= alpha
            bought = self.buy(j, tao, self.fee[j])
            self.alpha_out[j] += bought
            self.burned[j] += bought
            self.unconverted_gamma[key] -= alpha
