"""Price-drop simulation: every subnet stepped forward together, one block at a time, as the
chain's block hook does it (subtensor v498), with no trading.

Each block, in the chain's order (coinbase/block_step.rs `block_step`):
  1. emission shares from the moving (EMA) prices, the emission gate and the root sell flag
     (coinbase/subnet_emissions.rs, run_coinbase.rs `get_network_root_sell_flag`);
  2. injection at the pool price under the RootProp cap, a chain buy with the excess τ, and the α
     emission split into its slots (run_coinbase.rs `emit_to_subnets`);
  3. the epoch schedule (run_coinbase.rs `drain_pending`) and, at each subnet's epoch: withheld
     miner α burned or recycled, root's dividend queued for the validators' baskets, the gamma
     shares converted (subnets/gamma.rs `mint_gamma_emission`), and in the miners run the
     miners' α sold;
  4. the basket drain: one validator's queued root dividends a block
     (staking/basket_flush.rs `flush_pending_basket_deposits_block`);
  5. the moving prices (staking/stake_utils.rs `update_moving_price` and friends).
Then the block's transactions, which the chain does not make and this model assumes: with
ROOT_SELLING=chain, the root stakers claim at once what the block's drain deposited for them
(the shares it minted are burned and the deposited α is sold into its pool, as a staker's
`claim_root` would); and the TAO/USD feed is held at its last value, so the gamma mint never
finds it stale.

So the shares move as the moving prices follow the pools, exactly as on chain, and every
subnet's emission depends on every other's. That is why the subnets are stepped together.

Pools are Balancer weighted pools (swap balancer.rs): a sale or buy uses the pool's weights,
and an injection moves the weights so the price stays (`self.factor` is the weight ratio).
"""

from __future__ import annotations

import bisect
import hashlib
import math
from dataclasses import dataclass

import numpy as np

from .emission import DEFAULT_VALIDATOR_SHARE, GATE_BAR_INTERVAL, I32F32_MAX, I32F32_MIN_POSITIVE, TOTAL_SUPPLY, emits
from .model import Snapshot

BLOCKS_PER_DAY = 7200
DEFAULT_HORIZON_DAYS = (1, 7, 28)
FAST_WEIGHT = math.log(2) / 600     # BASKET_FAST_EMA_HALF_LIFE_BLOCKS = 600 (lib.rs 266)
GAMMA_SLIPPAGE = 0.02               # GAMMA_EMISSION_MAX_SLIPPAGE_BPS = 200 (lib.rs 320)
TAO_USD_MAX_AGE = 300               # TAO_USD_PRICE_MAX_AGE (lib.rs 323)
MIN_GAMMA = 100_000_000             # MIN_GAMMA_AMOUNT (lib.rs 317)
USD_STEP = 66_000 / 1e9             # TAO_USD_PRICE_MAX_STEP, a Perbill (lib.rs 326)
BAND = 0.02                         # BASKET_DIVIDEND_REFERENCE_BAND_BPS = 200 (basket_flush.rs 40)
BPS = 10_000
NAV_BPS = 10                        # BASKET_DIVIDEND_PRICE_IMPACT_BPS (lib.rs 255)
MINT_BPS = 200                      # BASKET_DIVIDEND_MINT_IMPACT_BPS (lib.rs 259)
DRAINED_FUND_DUST_DIVISOR = 100     # claim_root.rs 21
MAX_ROOT_CLAIM_WORK = 256           # lib.rs: deferred rate states a hotkey may hold
RAO = 1e9


@dataclass
class Drops:
    """Price drop in percent after each horizon, in the order the days were given."""
    root: tuple[float, ...]             # root selling (if set) and the other flows
    root_and_miners: tuple[float, ...]  # as above, with the miners selling too


@dataclass
class RunStats:
    """Counters of one run, for tests and the comparison with Part 3."""
    epochs: int = 0
    gamma_due: int = 0
    gamma_minted: int = 0
    shares_burned: int = 0
    flushes: int = 0
    credits: int = 0
    unsold: int = 0
    root_sold: float = 0.0


def _order_key(hotkey: str) -> bytes:
    """Where a hotkey sits in PendingBasketDeposits: Blake2_128Concat (lib.rs 1967)."""
    raw = bytes.fromhex(hotkey)
    return hashlib.blake2b(raw, digest_size=16).digest() + raw


def _netuid_key(netuid: int) -> bytes:
    return netuid.to_bytes(2, "little")  # Identity hasher over the SCALE u16


def _emission_for_issuance(issuance: float) -> float:
    if issuance >= TOTAL_SUPPLY:
        return 0.0
    return 1.0 / 2 ** math.floor(math.log2(1.0 / (1.0 - issuance / TOTAL_SUPPLY)))


def _sale_out(T, A, alpha_in, factor):
    """τ out for α in, fee-free: T (1 - (A / (A + Δα))^(w_base/w_quote)), the balancer's
    exp_base_quote (swap balancer.rs 139-208, swap_step.rs 227-239). `factor` is w_base/w_quote."""
    return -T * np.expm1(-factor * np.log1p(_ratio(alpha_in, A)))


def _buy_out(T, A, tao_in, factor):
    """α out for τ in, fee-free: A (1 - (T / (T + Δτ))^(w_quote/w_base)) (exp_quote_base,
    balancer.rs 210-212, swap_step.rs 183-195)."""
    return -A * np.expm1(-np.log1p(_ratio(tao_in, T)) / factor)


def _sale_out_1(T: float, A: float, alpha_in: float, factor: float) -> float:
    """`_sale_out` for one pool (plain floats, much faster than numpy on scalars)."""
    if A <= 0:
        return T if alpha_in > 0 else 0.0
    return -T * math.expm1(-factor * math.log1p(alpha_in / A))


def _buy_out_1(T: float, A: float, tao_in: float, factor: float) -> float:
    """`_buy_out` for one pool."""
    if T <= 0:
        return A if tao_in > 0 else 0.0
    return -A * math.expm1(-math.log1p(tao_in / T) / factor)


def _ratio(delta, reserve):
    """delta / reserve; an empty reserve gives everything (inf) for a positive delta."""
    return np.where(reserve > 0, delta / np.where(reserve > 0, reserve, 1.0), np.where(delta > 0, np.inf, 0.0))


class Chain:
    """The state one run steps forward."""

    def __init__(self, snap: Snapshot, root_sells: bool, miners_sell: bool):
        self.root_sells, self.miners_sell = root_sells, miners_sell
        nets = sorted(snap.subnets)
        self.nets = nets
        self.index = {n: i for i, n in enumerate(nets)}
        subs = [snap.subnets[n] for n in nets]
        f = np.array
        self.T = f([s.tao for s in subs], dtype=float)
        self.A = f([s.alpha_in for s in subs], dtype=float)
        self.iss = f([s.alpha_issuance for s in subs], dtype=float)
        # Balancer weight ratio (1-w)/w: pool price over τ/α.
        self.factor = f([(1 - s.quote_weight) / s.quote_weight if s.quote_weight else 1.0 for s in subs])
        self.mech1 = f([s.mechanism == 1 for s in subs])
        self.mp = f([s.moving_price for s in subs], dtype=float)
        self.has_fast = f([s.fast_price is not None for s in subs])
        self.fast = f([s.fast_price if s.fast_price is not None else 0.0 for s in subs])
        self.gp = f([s.gamma_price for s in subs], dtype=float)
        self.emit = f([emits(s) for s in subs])
        self.enabled = f([s.emission_enabled for s in subs])
        self.mb = f([min(s.miner_burned, 1.0) for s in subs])
        self.keep = 1 - self.mb
        w = f([s.weights for s in subs])
        self.w_recycle, self.w_val, self.w_miner = w[:, 1], w[:, 3], w[:, 4]
        self.gshare = f([s.gamma_share for s in subs])
        self.fee = f([s.fee_rate for s in subs])
        self.recycle_withheld = [s.recycles_withheld for s in subs]
        self.start_call = f([(s.first_emission - 1) if s.first_emission is not None else -1 for s in subs], dtype=float)
        self.halving = f([s.ema_halving for s in subs], dtype=float)
        self.ema_mask = (self.mech1 > 0) & (self.start_call >= 0)
        self.tempo = [s.tempo for s in subs]
        self.last = [s.last_epoch for s in subs]
        self.pea = [s.pending_epoch_at for s in subs]
        self.bsls = [s.blocks_since_step for s in subs]
        self.null = [s.null_consensus for s in subs]
        self.p_server = f([s.pending_server for s in subs], dtype=float)
        self.p_root = f([s.pending_root for s in subs], dtype=float)
        self.p_gamma = f([s.pending_gamma for s in subs], dtype=float)
        self.gamma_targets = [[(t, share) for t, share in s.gamma if t in self.index] for s in subs]
        self.subtoken = [s.subtoken_enabled for s in subs]
        self.gamma_ok = [snap.gamma_on and s.gamma_enabled and s.subtoken_enabled for s in subs]
        self.max_epochs = snap.max_epochs
        self.moving_alpha = snap.moving_alpha
        self.total_issuance = snap.total_issuance
        self.W = snap.root_tao * snap.tao_weight
        self.gate_bar = snap.gate_bar
        self.gate_h = snap.gate_exponent
        self.bar_rank, self.bar_quantile = snap.bar_rank, snap.bar_quantile
        # The feed is held at its last value when an oracle is set (see the module doc).
        self.usd_held = snap.tao_usd_fed_at is not None and snap.tao_usd_oracle
        self.usd_fed_at = snap.tao_usd_fed_at
        self.usd_accepted, self.usd_feed = snap.tao_usd_accepted, snap.tao_usd_feed
        self.alpha_out = np.zeros(len(nets))
        self.guard = np.zeros(len(nets))
        self._alpha_emission(np.ones(len(nets), dtype=bool))

        # Root dividends: the validators' slices, the queue, the baskets.
        r = snap.roots
        self.dividends = {self.index[n]: rows for n, rows in r.dividends.items() if n in self.index}
        self.takes = r.takes
        self.on_root = r.on_root
        self.deferred = set(r.deferred)
        self.deferred_hotkeys: dict[str, int] = {}
        for h, _ in self.deferred:
            self.deferred_hotkeys[h] = self.deferred_hotkeys.get(h, 0) + 1
        self.root_stake = r.root_stake
        self.basket_shares = r.basket_shares
        self.threshold = r.claim_threshold
        self.queue: dict[str, dict[int, float]] = {h: dict(rows) for h, rows in r.queue.items()}
        self.order = sorted(self.queue, key=_order_key)
        self.order_keys = [_order_key(h) for h in self.order]
        self.cursor = r.cursor
        self.hold: dict[str, np.ndarray] = {}
        self.cash: dict[str, float] = {}
        for h, rows in r.holdings.items():
            for n, a in rows.items():
                if n == 0:
                    self.cash[h] = a
                elif n in self.index:
                    self._holding(h)[self.index[n]] = a
        self.unconverted = dict(r.unconverted_gamma)
        self.credits: list[tuple[str, int, float]] = []  # (hotkey, subnet index, α) the drain deposited
        # (hotkey, shares, stakers' value, value) of the drain's mint this block, rao
        self.minted: tuple[str, int, int, int] | None = None
        self.stats = RunStats()

    # ---- helpers --------------------------------------------------------------------------

    def _holding(self, hotkey: str) -> np.ndarray:
        h = self.hold.get(hotkey)
        if h is None:
            h = self.hold[hotkey] = np.zeros(len(self.nets))
        return h

    def _alpha_emission(self, mask: np.ndarray) -> None:
        """block_emission.rs: 1 α a block, halved per halving of the remaining supply."""
        iss = self.iss[mask]
        with np.errstate(divide="ignore"):
            halvings = np.floor(np.log2(1.0 / np.maximum(1.0 - iss / TOTAL_SUPPLY, 1e-300)))
        out = np.where(iss >= TOTAL_SUPPLY, 0.0, 1.0 / 2.0**halvings)
        self.alpha_out[mask] = out
        self.guard[mask] = np.where(out > 0, TOTAL_SUPPLY * (1 - out / 2) * (1 - 1e-9), np.inf)

    def price(self, i: int) -> float:
        """current_alpha_price: the Balancer price."""
        return self.factor[i] * self.T[i] / self.A[i] if self.A[i] else 0.0

    def _sell(self, i: int, alpha: float, fee: float) -> float:
        """Sell α into pool i. τ out to the seller. The fee (a share of the input) goes to the
        block author: settle_alpha_fee_to_author (stake_utils.rs 1138) sells it into the same
        pool fee-free and pays the author the τ, so the whole input ends up in the pool."""
        net = alpha * (1 - fee)
        out = _sale_out_1(self.T[i], self.A[i], net, self.factor[i])
        self.A[i] += net
        self.T[i] -= out
        self._settle_fee(i, alpha - net)
        return out

    def _settle_fee(self, i: int, fee_alpha: float) -> None:
        """settle_alpha_fee_to_author (stake_utils.rs 1138-1162): the α fee sold fee-free, its τ
        leaves the pool for the block author."""
        if fee_alpha > 0:
            self.T[i] -= _sale_out_1(self.T[i], self.A[i], fee_alpha, self.factor[i])
            self.A[i] += fee_alpha

    def _buy(self, i: int, tao_in: float, fee: float) -> float:
        """Buy α from pool i with τ. α out."""
        net = tao_in * (1 - fee)
        out = _buy_out_1(self.T[i], self.A[i], net, self.factor[i])
        self.T[i] += net
        self.A[i] -= out
        return out

    def _recycle(self, i: int, alpha: float) -> None:
        """recycle_subnet_alpha (coinbase/alpha.rs 39): α out and issuance both fall."""
        self.iss[i] -= alpha

    # ---- 1 and 2: emission ----------------------------------------------------------------

    def _gate_bar(self, shares: np.ndarray, block: int) -> float:
        """maybe_update_emission_gate_bar (subnet_emissions.rs 415)."""
        if self.gate_bar > 0 and block % GATE_BAR_INTERVAL != 0:
            return self.gate_bar
        positive = np.sort(shares[shares > 0])[::-1]
        if not len(positive):
            return self.gate_bar
        if self.bar_rank > 0:
            return float(positive[min(self.bar_rank, len(positive)) - 1])
        hit = np.flatnonzero(np.cumsum(positive) >= self.bar_quantile)
        return float(positive[hit[0]] if len(hit) else positive[-1])

    def emission(self, block: int) -> None:
        e = self.emit > 0
        block_emission = _emission_for_issuance(self.total_issuance)
        mp = np.where(self.mech1 > 0, self.mp, 1.0)[e]
        total_mp = mp.sum()
        root_sell_flag = total_mp > 1.0
        price_share = mp / total_mp if total_mp else mp * 0
        weighted = price_share * self.keep[e]
        total = weighted.sum()
        shares = weighted / total if total > 0 else price_share
        self.gate_bar = self._gate_bar(shares, block)
        theta = self.gate_bar
        if theta > 0:
            ratio = np.divide(theta, shares, out=np.zeros_like(shares), where=shares > 0)
            with np.errstate(over="ignore"):
                power = np.where(ratio < I32F32_MIN_POSITIVE, 0.0, np.minimum(ratio**self.gate_h, I32F32_MAX))
            gated = np.where(shares > 0, shares / (1 + power), shares)
            total = gated.sum()
            if total > 0:
                shares = gated / total
        enabled = self.enabled[e] > 0
        if not enabled.all():
            total = shares[enabled].sum()
            shares = np.where(enabled, shares / total, 0.0) if total > 0 else shares * 0
        tao_emission = block_emission * shares
        self.total_issuance += block_emission

        # get_subnet_terms, then inject_and_maybe_swap (run_coinbase.rs 233, 94)
        if (self.iss[e] >= self.guard[e]).any():
            self._alpha_emission(e)
        T, A, iss = self.T[e], self.A[e], self.iss[e]
        alpha_out = self.alpha_out[e]
        rp = self.W / (self.W + iss)
        price = self.factor[e] * T / A
        alpha_in = tao_emission / price
        cap = rp * alpha_out
        capped = alpha_in > cap
        alpha_in = np.where(capped, cap, alpha_in)
        tao_in = np.where(capped, alpha_in * price, tao_emission)
        excess = tao_emission - tao_in
        # inject_and_maybe_swap puts them in the pool as whole rao (run_coinbase.rs 94-230).
        tao_in, alpha_in = np.floor(tao_in * RAO) / RAO, np.floor(alpha_in * RAO) / RAO
        # adjust_protocol_liquidity (swap impls.rs 99-171, balancer.rs 259-295): the pool takes
        # τ in and α in as they are, and the balancer's weights move so that the price stays.
        new_T, new_A = T + tao_in, A + alpha_in
        moved = (A > 0) & (new_T > 0)
        self.factor[e] = np.where(moved, self.factor[e] * T * new_A / np.where(moved, A * new_T, 1.0), self.factor[e])
        T, A = new_T, new_A
        buy = excess > 0
        bought = np.where(buy, _buy_out(T, A, np.where(buy, excess, 0.0), self.factor[e]), 0.0)
        T = np.where(buy, T + excess, T)
        A = A - bought
        # α out: burn, recycle and the pending amounts (emit_to_subnets, run_coinbase.rs 313-410)
        iss = iss + alpha_in + alpha_out - alpha_out * self.w_recycle[e]
        rp_now = self.W / (self.W + iss)
        root_alpha = np.minimum(alpha_out * DEFAULT_VALIDATOR_SHARE * rp_now, alpha_out * self.w_val[e])
        self.p_server[e] += alpha_out * self.w_miner[e]
        self.p_gamma[e] += alpha_out * self.gshare[e]
        if root_sell_flag:
            self.p_root[e] += root_alpha
        else:
            iss = iss - root_alpha
        self.T[e], self.A[e], self.iss[e] = T, A, iss

    # ---- 3: epochs ------------------------------------------------------------------------

    def epochs(self, block: int) -> None:
        """drain_pending (run_coinbase.rs 458) and the epochs it runs, in netuid order."""
        due = []
        for i, tempo in enumerate(self.tempo):
            self.bsls[i] = min(self.bsls[i] + 1, tempo + 1)
            if tempo == 0:
                continue
            pending = self.pea[i]
            if (pending > 0 and block >= pending) or self.bsls[i] > tempo or block - self.last[i] >= tempo:
                due.append(i)
        if not due:
            return
        cap = self.max_epochs
        first_null = next((i for i in due if self.null[i]), None)
        if first_null is not None:
            due = [first_null] + [i for i in due if i != first_null]
            cap = min(cap, 1)
        run = []
        for i in due:
            if len(run) >= cap:
                self.pea[i] = block + 1
                continue
            self.bsls[i] = 0
            run.append((i, self.p_server[i], self.p_root[i]))
            self.p_server[i] = self.p_root[i] = 0.0
            self.last[i] = block
            self.pea[i] = 0
        for i, server, root in sorted(run):
            self.stats.epochs += 1
            self._epoch(i, server, root, block)

    def _epoch(self, i: int, server: float, root: float, block: int) -> None:
        withheld = min(server * self.mb[i], server)
        if withheld > 0 and self.recycle_withheld[i]:
            self._recycle(i, withheld)
        self._queue_root(i, root)
        self._gamma(i, block)
        if self.miners_sell and server - withheld > 0:
            self._sell(i, server - withheld, self.fee[i])

    def _queue_root(self, i: int, root: float) -> None:
        """distribute_dividends_and_incentives' root part (run_coinbase.rs 940-975), with each
        validator's slice taken from the last epoch the chain ran (README, "Root selling").

        In U96F32 as the chain does it, held here as integers scaled by 2^32, each step rounded
        down: the take is Delegates / 65,535 (staking/helpers.rs 221-224), a validator's gross
        slice its queued α over (1 - take), its share of the total divided first, then the
        pending root α multiplied by the share (calculate_dividend_distribution,
        run_coinbase.rs 712-724), and the take taken off (run_coinbase.rs 945-949)."""
        if root <= 0:
            return
        one = 1 << 32
        slices = []
        for hotkey, net in self.dividends.get(i, ()):
            take = (round(self.takes.get(hotkey, 0.0) * 65_535) << 32) // 65_535
            if take < one:
                slices.append((hotkey, take, (round(net * RAO) << 64) // (one - take)))
        total = sum(g for _, _, g in slices)
        if total <= 0:
            self._recycle(i, root)
            return
        root_rao = round(root * RAO)
        for hotkey, take, gross in slices:
            alpha = root_rao * ((gross << 32) // total)
            # Queued as whole rao, truncated (tou64!, run_coinbase.rs 17 and 962).
            claimable = (alpha - ((take * alpha) >> 32)) >> 32
            if claimable > 0:
                self._enqueue_root_dividend(hotkey, i, claimable / RAO)

    def _enqueue_root_dividend(self, hotkey: str, i: int, alpha: float) -> None:
        """enqueue_root_dividend and record_deferred_dividend (staking/deferred_dividends.rs 91-200)."""
        n = self.nets[i]
        if self.deferred_hotkeys.get(hotkey):
            if (hotkey, n) not in self.deferred and self.deferred_hotkeys[hotkey] >= MAX_ROOT_CLAIM_WORK:
                self._recycle(i, alpha)  # BasketDepositPending: the whole credit is recycled
                return
            # Whole rao: real = alpha x root / total rounded down (mul_div_u64, claim_root.rs
            # 143), the fund's share is the rest (deferred_dividends.rs 108-113).
            escrow = math.floor(self.cash.get(hotkey, 0.0) * RAO)
            total = math.floor(self.root_stake.get(hotkey, 0.0) * RAO)
            alpha_rao = round(alpha * RAO)
            real_rao = alpha_rao * (total - escrow) // total if total else 0
            real, fund = real_rao / RAO, (alpha_rao - real_rao) / RAO
            if fund > 0 and escrow > 0 and self.basket_shares.get(hotkey, 0) > 0:
                self._holding(hotkey)[i] += fund  # the fund's own: no shares, no claimant
            elif fund > 0:
                self._recycle(i, fund)
            if real <= 0:
                return  # the row is removed, then what was queued before is put back
            if (hotkey, n) not in self.deferred:
                self.deferred.add((hotkey, n))
                self.deferred_hotkeys[hotkey] += 1
            alpha = real
        self._queue_add(hotkey, n, alpha)

    def _queue_add(self, hotkey: str, n: int, alpha: float) -> None:
        rows = self.queue.get(hotkey)
        if rows is None:
            rows = self.queue[hotkey] = {}
            key = _order_key(hotkey)
            at = bisect.bisect_left(self.order_keys, key)
            self.order.insert(at, hotkey)
            self.order_keys.insert(at, key)
        rows[n] = rows.get(n, 0.0) + alpha

    def _queue_remove(self, hotkey: str, n: int) -> None:
        rows = self.queue.get(hotkey)
        if rows is None or n not in rows:
            return
        del rows[n]
        if not rows:
            del self.queue[hotkey]
            at = self.order.index(hotkey)
            del self.order[at], self.order_keys[at]

    def _gamma(self, i: int, block: int) -> None:
        """mint_gamma_emission (subnets/gamma.rs 330): allot, then convert each share on its own."""
        targets = self.gamma_targets[i]
        if not targets:
            return
        pending = self.p_gamma[i]
        total = sum(share for _, share in targets)
        if pending > 0 and total > 0:
            for t, share in targets:
                key = (self.nets[i], t)
                self.unconverted[key] = self.unconverted.get(key, 0.0) + pending * share / total
            self.p_gamma[i] = 0.0
        for t, _ in targets:
            key = (self.nets[i], t)
            if self.unconverted.get(key, 0.0) > 0:
                self.stats.gamma_due += 1
                if self._gamma_share(i, self.index[t], key, block):
                    self.stats.gamma_minted += 1

    def _gamma_share(self, i: int, j: int, key: tuple[int, int], block: int) -> bool:
        """mint_gamma_emission_share (gamma.rs 338): sell the source's α down to a 2% floor, buy the
        target's α up to a 2% ceiling, and burn it. All or nothing."""
        unconverted = self.unconverted[key]
        if not self.subtoken[i] or not self.gamma_ok[j]:
            return False
        if not self.usd_held and (self.usd_fed_at is None or block - self.usd_fed_at > TAO_USD_MAX_AGE):
            return False  # mint_tao_usd_price: TaoUsdPriceUnavailable
        if not (self.has_fast[i] and self.has_fast[j]):
            return False
        spot_i, spot_j = self.price(i), self.price(j)
        # gamma_emission_price_limits (gamma.rs 284-302): limit prices in whole rao a unit, truncated.
        floor = math.floor((1 - GAMMA_SLIPPAGE) * max(self.fast[i], spot_i) * RAO) / RAO
        ceiling = math.floor((1 + GAMMA_SLIPPAGE) * min(self.fast[j], spot_j) * RAO) / RAO
        if ceiling <= spot_j or spot_i <= floor:
            return False
        # get_max_amount_add(target, ceiling): τ, fee included, that takes the target to the ceiling.
        # On the balancer the price after Δτ in is f T'^(1+1/f) / (A T^(1/f)), with f = w_base/w_quote.
        f_j = self.factor[j]
        target_T = (ceiling * self.A[j] * self.T[j] ** (1 / f_j) / f_j) ** (f_j / (1 + f_j))
        room_tao = (target_T - self.T[j]) / (1 - self.fee[j])
        alpha = min(unconverted, room_tao / spot_i, 1000 * self.A[i])
        if alpha <= 0:
            return False
        # The sale, partly filled where it would take the price under the floor.
        # On the balancer the price after Δα in is f T A^f / A'^(1+f), with f = w_base/w_quote.
        fee_i, f_i = self.fee[i], self.factor[i]
        net = alpha * (1 - fee_i)
        alpha_sold = alpha
        lowest_A = (f_i * self.T[i] * self.A[i] ** f_i / floor) ** (1 / (1 + f_i))
        if self.A[i] + net > lowest_A:
            net = lowest_A - self.A[i]
            alpha_sold = net / (1 - fee_i)
        if net <= 0:
            return False
        tao = _sale_out_1(self.T[i], self.A[i], net, f_i)
        mark = min(self.gp[j], spot_j)
        net_j = tao * (1 - self.fee[j])
        bought = _buy_out_1(self.T[j], self.A[j], net_j, self.factor[j])
        # gamma_for_alpha (gamma.rs 202): value in rao times the USD price (1e9 units) over 1e9.
        if mark * bought * self._usd_price(block) < MIN_GAMMA:
            return False  # AmountTooLow
        self.A[i] += net
        self.T[i] -= tao
        self._settle_fee(i, alpha_sold - net)
        self._buy(j, tao, self.fee[j])
        rest = unconverted - alpha_sold
        if rest > 0:
            self.unconverted[key] = rest
        else:
            del self.unconverted[key]
        return True

    def _usd_price(self, block: int) -> float:
        """tao_usd_price_at (subnets/tao_usd_price.rs 11): accepted climbs to the feed by at most
        0.0066% of itself a block."""
        blocks = max(block - (self.usd_fed_at or block), 0)
        return min(self.usd_accepted + math.ceil(USD_STEP * self.usd_accepted) * blocks, self.usd_feed)

    # ---- 4: the basket drain --------------------------------------------------------------

    def _quote(self, i: int, alpha: float) -> float | None:
        """try_realizable_tao_for_alpha (basket_views.rs 31): the fee-free sale quote of a holding,
        in whole rao. None: the pool is terminally too shallow for it (a sale of a few rao that
        returns no τ fails with ReservesTooLow, swap_step.rs 139)."""
        if alpha <= 0:
            return 0.0
        if not self.mech1[i]:
            return math.floor(alpha * RAO) / RAO
        out = math.floor(_sale_out_1(self.T[i], self.A[i], alpha, self.factor[i]) * RAO)
        return out / RAO if out > 0 else None

    def flush(self) -> None:
        """flush_pending_basket_deposits_block (basket_flush.rs 370): the first queue key after
        the cursor names the hotkey, and its rows after the cursor are visited."""
        if not self.order:
            self.cursor = None
            return
        hotkey, start = None, None
        if self.cursor is None:
            hotkey = self.order[0]
        else:
            ckey, cnet = self.cursor[:-2], self.cursor[-2:]
            at = bisect.bisect_left(self.order_keys, ckey)
            if at < len(self.order) and self.order_keys[at] == ckey:
                if any(_netuid_key(n) > cnet for n in self.queue[self.order[at]]):
                    hotkey, start = self.order[at], cnet
                else:
                    at += 1
            if hotkey is None:
                if at >= len(self.order):
                    self.cursor = None  # the end of the map: this block's turn resets the cursor
                    return
                hotkey = self.order[at]
        self.stats.flushes += 1
        rows = self.queue[hotkey]
        visit = sorted((n for n in rows if start is None or _netuid_key(n) > start), key=_netuid_key)
        on_root = hotkey in self.on_root
        batch = []
        for n in visit:
            alpha = rows[n]
            i = self.index.get(n)
            if i is None:
                continue
            if not on_root and (hotkey, n) not in self.deferred:
                self._queue_remove(hotkey, n)  # a root straggler's credit is recycled
                self._recycle(i, alpha)
                continue
            if self.mech1[i]:
                anchor = self.fast[i] if self.has_fast[i] and self.fast[i] > 0 else None
            else:
                anchor = 1.0
            if anchor is not None and anchor * alpha < self.threshold:
                continue  # dust stays queued
            batch.append((n, i, alpha))
        if visit:
            self.cursor = _order_key(hotkey) + _netuid_key(visit[-1])
        if not batch:
            return
        for n, _, _ in batch:
            self._queue_remove(hotkey, n)
        self._deposit(hotkey, batch)

    def _deposit(self, hotkey: str, batch: list[tuple[int, int, float]]) -> None:
        """deposit_root_alpha_batch and try_accumulate_root_alpha_batch (basket_flush.rs 478-771).
        A refused credit, or a refused batch, goes back into the queue."""
        escrow = self.cash.get(hotkey, 0.0)
        claimants = self.root_stake.get(hotkey, 0.0) - escrow
        deferred = bool(self.deferred_hotkeys.get(hotkey))
        if not deferred and not (claimants > 0 or (escrow > 0 and self.basket_shares.get(hotkey, 0) > 0)):
            for _, i, alpha in batch:
                self._recycle(i, alpha)
            return
        hold = self._holding(hotkey)
        held = hold > 0
        spot = self.factor * np.divide(self.T, self.A, out=np.zeros_like(self.T), where=self.A > 0)
        values = np.where(self.mech1 > 0, np.floor(_sale_out(self.T, self.A, hold, self.factor) * RAO), np.floor(hold * RAO)) / RAO
        held = held & (values > 0)  # a holding worth nothing needs no anchor (basket_flush.rs 831)
        nav = float(values.sum()) + escrow
        escrow_rao = round(escrow * RAO)
        nav_rao = int(np.round(values * RAO).sum()) + escrow_rao
        if (held & (self.mech1 > 0) & ~((self.has_fast > 0) & (self.fast > 0) & (spot > 0))).any():
            for n, _, alpha in batch:
                self._queue_add(hotkey, n, alpha)  # a holding with no anchor: SlippageTooHigh
            return
        inband = (self.fast * (1 - BAND) <= spot) & (spot <= self.fast * (1 + BAND))
        rebase = np.divide(self.fast, spot, out=np.ones_like(spot), where=spot > 0)
        # basket_dividend_reference_value (basket_flush.rs 826-867): each out-of-band value is
        # rebased to the fast price in whole rao, rounded down.
        rebased = np.floor(np.round(values * RAO) * rebase)
        reference_nav = int(np.where(inband | (self.mech1 == 0), np.round(values * RAO), rebased).sum()) + escrow_rao
        # The admission checks are integer rao, as ensure_basket_dividend_price_impact does them
        # in U256 (basket_flush.rs 877-905).
        added = reference_added = origin_error = 0
        accepted, requeued, deltas, recycled = [], [], [], []
        for n, i, alpha in batch:
            # try_accumulate_basket_credit (basket_flush.rs 773): a holding the pool cannot buy
            # back, before or after the credit, has the credit recycled, and a deferred right
            # is closed with no shares.
            before, after = self._quote(i, hold[i]), self._quote(i, hold[i] + alpha)
            if before is None or after is None:
                recycled.append((n, i, alpha))
                continue
            delta = round(after * RAO) - round(before * RAO)
            if self.mech1[i]:
                if not (self.has_fast[i] and self.fast[i] > 0 and spot[i] > 0):
                    requeued.append((n, i, alpha))
                    continue
                reference = math.floor(delta * self.fast[i] / spot[i])  # whole rao, down
            else:
                reference = delta
            if deferred and (delta <= 0 or abs(reference - delta) * BPS > reference * MINT_BPS):
                requeued.append((n, i, alpha))  # this credit alone is re-queued
                continue
            hold[i] += alpha
            accepted.append((n, i, alpha))
            deltas.append(delta)
            added += delta
            reference_added += reference
            origin_error += abs(reference - delta)
        # convert_deferred_dividend fails the whole batch on a credit with no deferred right.
        ok = not deferred or all((hotkey, n) in self.deferred for n, _, _ in recycled)
        if accepted and ok:
            ok = (abs(reference_nav - nav_rao) * BPS <= reference_nav * NAV_BPS
                  and origin_error * BPS <= reference_added * MINT_BPS)
            if ok and nav_rao and reference_nav and reference_added:
                live, reference = added * reference_nav, reference_added * nav_rao
                ok = abs(live - reference) * BPS <= reference * MINT_BPS
            if ok and deferred:
                ok = self._mint_deferred(hotkey, nav_rao, accepted, deltas)
            elif ok:
                ok = self._mint(hotkey, nav_rao, added, claimants, escrow)
        if not ok:  # the whole batch is rolled back and re-queued
            for n, i, alpha in accepted:
                hold[i] -= alpha
            requeued = batch
            accepted = recycled = []
        for n, i, alpha in recycled:
            self._recycle(i, alpha)
            if deferred and (hotkey, n) in self.deferred:
                self.deferred.discard((hotkey, n))
                self.deferred_hotkeys[hotkey] -= 1
        for n, _, alpha in requeued:
            self._queue_add(hotkey, n, alpha)
        for n, i, alpha in accepted:
            self.credits.append((hotkey, i, alpha))
            self.stats.credits += 1
            if deferred:  # convert_deferred_dividend took the rate
                self.deferred.discard((hotkey, n))
                self.deferred_hotkeys[hotkey] -= 1

    # Shares are whole units and values whole rao, as on chain: whether a mint succeeds can
    # turn on the rounding.

    @staticmethod
    def _shares_for_value(value: int, nav: int, outstanding: int) -> int:
        """basket_shares_for_value (claim_root.rs 155)."""
        if outstanding == 0:
            return value
        if nav == 0:
            return value if outstanding <= value // DRAINED_FUND_DUST_DIVISOR else 0
        return value * outstanding // nav

    def _mint(self, hotkey: str, nav: int, value: int, claimants: float, escrow: float) -> bool:
        """mint_basket_dividend_shares (claim_root.rs 191), NAV and value in rao. False: the
        batch rolls back."""
        outstanding = self.basket_shares.get(hotkey, 0)
        total_root, escrow_root = round(claimants * RAO), round(escrow * RAO)
        if not (total_root > 0 or (escrow_root > 0 and outstanding > 0)):
            return False
        stakers = value * total_root // (total_root + escrow_root)
        shares = self._shares_for_value(stakers, nav + value - stakers, outstanding)
        if total_root == 0:
            return True
        # The per-staker rate increment, shares / total_root in I96F32, must not round to zero.
        if shares == 0 or shares * 2**32 < total_root:
            return False
        self.basket_shares[hotkey] = outstanding + shares
        self.minted = (hotkey, shares, stakers, value)
        return True

    def _mint_deferred(self, hotkey: str, nav: int, accepted: list, deltas: list[int]) -> bool:
        """The deferred branch of try_accumulate_root_alpha_batch (basket_flush.rs 737-770)."""
        if any((hotkey, n) not in self.deferred for n, _, _ in accepted):
            return False  # convert_deferred_dividend: missing dividend entitlement
        outstanding = self.basket_shares.get(hotkey, 0)
        values = deltas
        total = sum(values)
        minted = self._shares_for_value(total, nav, outstanding)
        if minted == 0 or total == 0:
            return False
        allocated = sum(minted * v // total for v in values)
        if allocated == 0:
            return False
        self.basket_shares[hotkey] = outstanding + allocated
        self.minted = (hotkey, allocated, total, total)  # a deferred fund mints for stakers only
        return True

    # ---- 5: moving prices, and the block's transactions -----------------------------------

    def prices(self, block: int) -> None:
        """update_moving_prices (block_step.rs 55): the slow EMA, the fast EMA, the gamma price."""
        spot = self.factor * np.divide(self.T, self.A, out=np.zeros_like(self.T), where=self.A > 0)
        m = self.ema_mask
        since = block - self.start_call[m]
        alpha = self.moving_alpha * since / (since + self.halving[m])
        # Stored as I96F32 (stake_utils.rs 84-87): 32 fractional bits, truncated each block.
        self.mp[m] = np.floor((alpha * np.minimum(spot[m], 1.0) + (1 - alpha) * self.mp[m]) * 2.0**32) / 2.0**32
        dyn = self.mech1 > 0
        self.fast = np.where(dyn, np.where(self.has_fast > 0, self.fast + (spot - self.fast) * FAST_WEIGHT, spot),
                             self.fast)
        self.has_fast = np.where(dyn, 1.0, self.has_fast)
        rise = np.minimum(np.maximum(spot - self.gp, 0.0), self.gp)
        self.gp = np.where(self.gp == 0, spot, np.minimum(self.gp + rise * FAST_WEIGHT, spot))

    def transactions(self, block: int) -> None:
        """This model's assumed claims: the root stakers claim at once what the block's drain
        deposited for them. The shares it minted are burned, as a claim burns the shares it
        redeems (root_claim_for_hotkey_into, claim_root.rs 981-987), and the deposited α is
        sold into its origin pool, fee-free, as a claim sells a holding
        (sell_basket_alpha_for_root_tao, claim_root.rs 2179). A deposit that minted nothing
        has no claimant and stays. And the oracle's feed, held at its last value
        (do_feed_tao_usd_price, tao_usd_price.rs 31)."""
        if self.usd_held:
            self.usd_accepted = self._usd_price(block)
            self.usd_fed_at = block
        if self.root_sells and self.minted:
            hotkey_m, minted, stakers, value = self.minted
            sold = False
            for hotkey, i, alpha in self.credits:
                # Only the stakers' part is theirs to claim; the escrow slot's part of the value
                # (the fund's own yield, claim_root.rs 208-216) stays in the fund. Whole rao,
                # rounded down (mul_div_u64, claim_root.rs 143).
                alpha = (round(alpha * RAO) * stakers // value) / RAO
                if alpha <= 0:
                    continue
                # A credit worth under 1 rao cannot be sold (ReservesTooLow, swap_step.rs 139):
                # it stays in the basket.
                if _sale_out_1(self.T[i], self.A[i], alpha, self.factor[i]) * RAO < 1:
                    self.stats.unsold += 1
                    continue
                self.hold[hotkey][i] -= alpha
                self._sell(i, alpha, 0.0)
                self.stats.root_sold += alpha
                sold = True
            if sold:  # an unsold credit is worth under 1 rao, and so is its part of the shares
                self.basket_shares[hotkey_m] = max(self.basket_shares.get(hotkey_m, 0) - minted, 0)
                self.stats.shares_burned += minted
        self.credits = []
        self.minted = None

    def step(self, block: int) -> None:
        self.emission(block)
        self.epochs(block)
        self.flush()
        self.prices(block)
        self.transactions(block)

    def spot(self) -> np.ndarray:
        return np.divide(self.T, self.A, out=np.zeros_like(self.T), where=self.A > 0)


def run(snap: Snapshot, root_sells: bool, miners_sell: bool,
        days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> tuple[dict[int, tuple[float, ...]], RunStats]:
    """Step every subnet `max(days)` days. Each subnet's spot-price drop in percent at each of `days`."""
    chain = Chain(snap, root_sells, miners_sell)
    start = chain.spot()
    out: dict[int, list[float]] = {n: [] for n in chain.nets}
    checkpoints = {d * BLOCKS_PER_DAY for d in days}
    for b in range(1, max(checkpoints) + 1):
        chain.step(snap.block + b)
        if b in checkpoints:
            end = chain.spot()
            for i, n in enumerate(chain.nets):
                out[n].append(100 * (1 - end[i] / start[i]) if start[i] and end[i] else 0.0)
    return {n: tuple(v) for n, v in out.items()}, chain.stats


def gamma_tao(snap: Snapshot) -> dict[int, float]:
    """τ per block each subnet receives from gamma buys (its α bought and burned), at current prices."""
    out: dict[int, float] = {}
    for s in snap.subnets.values():
        for target, share in s.gamma:
            out[target] = out.get(target, 0.0) + s.alpha_out_emission * share * s.pool_price
    return out


def price_drops(snap: Snapshot, netuids: list[int], root_sells: bool,
                days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> dict[int, Drops]:
    """`days` must be ascending and distinct. Two runs: selling as set, and with the miners too."""
    plain, _ = run(snap, root_sells, False, days)
    miners, _ = run(snap, root_sells, True, days)
    zeros = (0.0,) * len(days)
    return {n: Drops(plain.get(n, zeros), miners.get(n, zeros)) for n in netuids}
