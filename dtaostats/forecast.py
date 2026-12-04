"""Price forecast: every subnet stepped forward together under the spec-498 block hook.

The chain's rules are followed in floating point (`exact.py` has them bit for bit, and
`--check` proves those against the chain; `tests/test_forecast.py` checks that this float
version follows the exact one). Nobody trades. Two behaviours are assumptions and
therefore settings:

* root selling: the share of root's dividend alpha that is sold when the subnet's epoch
  pays it out (default 1.0, as dtaostats.io assumes). The chain itself never sells it: it
  goes to the root validators' baskets and is sold when stakers claim.
* miner selling (the `est_*` scenario): miners sell the incentive they are paid at each
  epoch, with the swap fee.

Per block (or per `step` blocks taken together), in the order of `block_step`:
  1. TAO emission from total issuance (halvings), shared by EMA moving price, scaled by
     (1 - MinerBurned), through the emission gate (bar re-ranked every 360 blocks), with
     emission-disabled subnets' share given to the others.
  2. Injection: alpha capped at RootProp x alpha emission, the rest of the TAO buys alpha
     for the protocol (balancer pool, no fee); the balancer weight keeps the price.
  3. Alpha emission split by the subnet's emission weights; root's cut off the validator
     slot (or recycled while the sum of moving prices is at most 1); gamma shares.
  4. Epochs (tempo, LastEpochBlock): withheld miner alpha burned or recycled
     (MinerBurned, RecycleOrBurn), gamma shares sold into the subnet's pool within the
     2% floor and the target's alpha bought and burned within its 2% ceiling, root alpha
     and (scenario) miner alpha sold.
  5. Moving prices (slow EMA for emission, fast EMA and gamma price).
"""
from __future__ import annotations

import math

from .exact import EMISSION_BAR_UPDATE_INTERVAL

U64 = float(1 << 64)
U32 = float(1 << 32)
E9 = 1e9
PERQ = 1e18
FAST_W = 0.6931471805599453 / 600
DEFAULT_V = ((1 << 64) - 1 - (11_796 * ((1 << 64) - 1)) // 65_535) // 2 / ((1 << 64) - 1)
GAMMA_SLIPPAGE = 0.02


def emission_for_issuance(issuance_rao: float) -> float:
    """get_block_emission_for_issuance in floats: 1 per block, halving every half-supply."""
    ratio = issuance_rao / 21e15
    if ratio >= 1:
        return 0.0
    k = math.floor(math.log2(1.0 / (1.0 - ratio)) + 1e-15)
    return 1e9 / (1 << max(k, 0))


class Sim:
    """State in rao (floats) for all non-root subnets, stepped forward together."""

    def __init__(self, snap: dict, root_sell: float = 1.0, miner_sell: bool = False,
                 feed_tao_usd: bool = True, fee_on_root_sales: bool = False,
                 epoch_effects: bool = True):
        g = snap["globals"]
        subs = snap["subnets"]
        self.block = snap["block"]
        self.issuance = float(g["total_issuance"])
        self.tao_weight = g["tao_weight"] / ((1 << 64) - 1)
        self.root_tao = float(subs[0]["tao_in"]) if 0 in subs else 0.0
        self.bar = g["gate_bar"] / U64
        self.rank = g["bar_rank"]
        self.h = g["gate_exponent"] / U64
        self.quantile = g["bar_quantile"] / U64
        self.moving_alpha = g["moving_alpha"] / U32
        self.root_sell = root_sell
        self.miner_sell = miner_sell
        self.gamma_ok = g.get("gamma_enabled", True) and feed_tao_usd
        self.fee_on_root = fee_on_root_sales
        self.epoch_effects = epoch_effects
        self.netuids = sorted(n for n in subs if n != 0)
        self.idx = {n: i for i, n in enumerate(self.netuids)}
        ns = [subs[n] for n in self.netuids]
        self.T = [float(s["tao_in"]) for s in ns]
        self.A = [float(s["alpha_in"]) for s in ns]
        self.O = [float(s["alpha_out"]) for s in ns]
        self.P = [float(s["protocol_alpha"]) for s in ns]
        self.res_t = [float(s["tao_reservoir"]) for s in ns]
        self.res_a = [float(s["alpha_reservoir"]) for s in ns]
        self.q = [s["balancer_quote"] / PERQ for s in ns]
        self.mech = [s["mechanism"] for s in ns]
        self.m = [max(s["moving_price"], 0) / U32 if s["mechanism"] == 1 else 1.0 for s in ns]
        self.fast = [None if s["fast_price"] is None else s["fast_price"] / U64 for s in ns]
        self.gprice = [s["gamma_price"] / U64 for s in ns]
        self.first = [s["first_emission"] for s in ns]
        self.halving = [float(s["ema_halving"]) for s in ns]
        self.emit = [s["first_emission"] is not None and s["subtoken"] and s["reg_allowed"] for s in ns]
        self.enabled = [s["emission_enabled"] for s in ns]
        self.burned_frac = [min(s["miner_burned"] / U32, 1.0) for s in ns]
        ew = [list(s["emission_weights"]) + [0] * 5 for s in ns]
        W = float((1 << 64) - 1)
        self.w_burn = [e[0] / W for e in ew]
        self.w_rec = [e[1] / W for e in ew]
        self.w_owner = [e[2] / W for e in ew]
        self.w_val = [e[3] / W for e in ew]
        self.w_miner = [e[4] / W for e in ew]
        self.gamma = [[(t, v / W) for t, v in s["gamma_shares"]] for s in ns]
        self.gamma_enabled = [s["gamma_enabled"] for s in ns]
        self.recycle = [s["recycle_or_burn"] == 1 for s in ns]
        self.fee = [s["fee_rate"] / 65535.0 for s in ns]
        self.tempo = [s["tempo"] for s in ns]
        self.last_epoch = [s["last_epoch"] for s in ns]
        self.pend_miner = [float(s["pending_server"]) for s in ns]
        self.pend_root = [float(s["pending_root"]) for s in ns]
        self.pend_gamma = [float(s["pending_gamma"]) for s in ns]
        self.unconverted: dict[tuple[int, int], float] = {
            (self.idx[n], int(t)): float(v) for n in self.netuids
            for t, v in subs[n].get("unconverted", {}).items()}
        self.burned = [0.0] * len(ns)
        self.sold_root_tao = 0.0
        self.sold_miner_tao = 0.0

    # -- pool math (balancer) --------------------------------------------------------------
    def price(self, i: int) -> float:
        if self.mech[i] != 1:
            return 1.0
        if self.A[i] <= 0:
            return 0.0
        q = self.q[i]
        return (1.0 - q) / q * self.T[i] / self.A[i]

    def _buy(self, i: int, tao: float, fee: float = 0.0) -> float:
        """Buy alpha with `tao` (fee leaves the pool for the block author); alpha out."""
        dy = tao * (1.0 - fee)
        T, A, q = self.T[i], self.A[i], self.q[i]
        if dy <= 0 or A <= 0:
            return 0.0
        dx = A * -math.expm1(q / (1.0 - q) * math.log(T / (T + dy)))
        self.T[i] = T + dy
        self.A[i] = A - dx
        self.O[i] += dx
        return dx

    def _sell(self, i: int, alpha: float, fee: float = 0.0) -> float:
        """Sell alpha; the fee alpha is sold fee-free for the author, so all alpha enters
        the pool and the author's TAO leaves it. Returns the seller's TAO."""
        T, A, q = self.T[i], self.A[i], self.q[i]
        if alpha <= 0 or T <= 0:
            return 0.0
        dy = T * -math.expm1((1.0 - q) / q * math.log(A / (A + alpha)))
        self.T[i] = T - dy
        self.A[i] = A + alpha
        self.O[i] -= alpha
        return dy * (1.0 - fee)

    # -- emission ----------------------------------------------------------------------------
    def shares(self, block: int) -> list[float]:
        n = len(self.netuids)
        mp = [self.m[i] if self.emit[i] else 0.0 for i in range(n)]
        tot = sum(mp)
        sh = [x / tot if tot > 0 else 0.0 for x in mp]
        wt = [sh[i] * (1.0 - self.burned_frac[i]) for i in range(n)]
        tw = sum(wt)
        if tw > 0:
            sh = [x / tw for x in wt]
        if self.bar <= 0 or block % EMISSION_BAR_UPDATE_INTERVAL == 0:
            pos = sorted((x for i, x in enumerate(sh) if self.emit[i] and x > 0), reverse=True)
            if self.rank > 0:
                theta = pos[self.rank - 1] if len(pos) >= self.rank else (pos[-1] if pos else 0.0)
            else:
                cum = theta = 0.0
                for x in pos:
                    cum += x
                    theta = x
                    if cum >= self.quantile:
                        break
            if theta > 0:
                self.bar = theta
        if self.bar > 0:
            th, h = self.bar, self.h
            gated = [x / (1.0 + (th / x) ** h) if x > 0 else 0.0 for x in sh]
            t2 = sum(gated)
            if t2 > 0:
                sh = [x / t2 for x in gated]
        if not all(self.enabled[i] for i in range(n) if self.emit[i]):
            es = sum(sh[i] for i in range(n) if self.enabled[i] and self.emit[i])
            sh = [sh[i] / es if (self.enabled[i] and es > 0) else 0.0 for i in range(n)]
        return sh

    # -- one step of k blocks ------------------------------------------------------------------
    def step(self, k: int = 1) -> None:
        block = self.block + 1
        n = len(self.netuids)
        tao_em = emission_for_issuance(self.issuance)
        self.issuance += tao_em * k
        sh = self.shares(block)
        root_sell = sum(self.m[i] for i in range(n) if self.emit[i]) > 1.0
        x_root = self.root_tao * self.tao_weight
        for i in range(n):
            if not self.emit[i]:
                continue
            T, A = self.T[i], self.A[i]
            iss = A + self.O[i] + self.res_a[i]
            a_em = emission_for_issuance(iss) * k
            rp = x_root / (x_root + iss) if x_root + iss > 0 else 0.0
            p = self.price(i)
            t_em = tao_em * sh[i] * k
            t_in = t_em
            a_in = t_em / p if p > 0 else 0.0
            cap = rp * a_em
            if a_in > cap:
                a_in = cap
                t_in = a_in * p
            excess = t_em - t_in
            if excess > 0:
                self.P[i] += self._buy(i, excess)
            # inject, keeping the price (weights move)
            T, A, q = self.T[i], self.A[i], self.q[i]
            nt, na = T + t_in, A + a_in
            q1 = (1.0 - q) * T * na
            q2 = q * A * nt
            if q1 + q2 > 0:
                self.q[i] = q2 / (q1 + q2)
            self.T[i], self.A[i] = nt, na
            # alpha out split
            self.O[i] += a_em
            if self.w_burn[i]:
                self.burned[i] += a_em * self.w_burn[i]
            if self.w_rec[i]:
                self.O[i] -= a_em * self.w_rec[i]
            iss2 = self.A[i] + self.O[i] + self.res_a[i]
            rshare = min(DEFAULT_V * x_root / (x_root + iss2), self.w_val[i]) if x_root + iss2 > 0 else 0.0
            root_alpha = a_em * rshare
            self.pend_miner[i] += a_em * self.w_miner[i]
            if self.gamma[i]:
                self.pend_gamma[i] += a_em * sum(v for _, v in self.gamma[i])
            if root_sell:
                self.pend_root[i] += root_alpha
            else:
                self.O[i] -= root_alpha
        last = block + k - 1
        for i in range(n):
            t = self.tempo[i]
            if t and last - self.last_epoch[i] >= t:
                self.last_epoch[i] = last
                if self.epoch_effects:
                    self._epoch(i)
        for i in range(n):
            if self.mech[i] != 1:
                continue
            spot = self.price(i)
            if self.first[i] is not None:
                # The chain stores the moving price as I96F32: each block's update is
                # floored to 2^-32, a drift that adds up over weeks, so it is kept here.
                start = self.first[i] - 1
                cap = min(spot, 1.0)
                m = self.m[i]
                h = self.halving[i]
                ma = self.moving_alpha
                for blk in range(block, last + 1):
                    b = blk - start
                    a = ma * b / (b + h)
                    m = math.floor((a * cap + (1.0 - a) * m) * U32) / U32
                self.m[i] = m
            fw = 1.0 - (1.0 - FAST_W) ** k
            f = self.fast[i]
            self.fast[i] = spot if f is None else f + (spot - f) * fw
            gp = self.gprice[i]
            self.gprice[i] = spot if gp == 0 else min(gp + min(spot - gp, gp) * fw, spot)
        self.block = last

    def _epoch(self, i: int) -> None:
        miner = self.pend_miner[i]
        self.pend_miner[i] = 0.0
        withheld = miner * self.burned_frac[i]
        if self.recycle[i]:
            self.O[i] -= withheld
        else:
            self.burned[i] += withheld
        if self.miner_sell and miner - withheld > 0:
            self.sold_miner_tao += self._sell(i, miner - withheld, self.fee[i])
        root = self.pend_root[i]
        self.pend_root[i] = 0.0
        if root > 0 and self.root_sell > 0:
            self.sold_root_tao += self._sell(i, root * self.root_sell, self.fee[i] if self.fee_on_root else 0.0)
        if self.gamma[i] and self.gamma_ok:
            self._gamma(i)

    def _gamma(self, i: int) -> None:
        """allot_gamma_emission + mint_gamma_emission_share, in floats. Alpha a share cannot
        convert stays allotted to it for the next epoch (UnconvertedGammaEmission)."""
        pending = self.pend_gamma[i]
        total = sum(v for _, v in self.gamma[i])
        if total <= 0:
            return
        self.pend_gamma[i] = 0.0
        for target, share in self.gamma[i]:
            key = (i, target)
            amount = self.unconverted.get(key, 0.0) + pending * share / total
            self.unconverted[key] = amount
            j = self.idx.get(target)
            if amount <= 0 or j is None or not self.gamma_enabled[j]:
                continue
            p_own = self.price(i)
            p_tgt = self.price(j)
            if p_own <= 0 or p_tgt <= 0:
                continue
            floor = (1 - GAMMA_SLIPPAGE) * max(self.fast[i] or p_own, p_own)
            ceil = (1 + GAMMA_SLIPPAGE) * min(self.fast[j] or p_tgt, p_tgt)
            q_own, q_tgt = self.q[i], self.q[j]
            # most alpha the own pool takes before its price reaches the floor
            max_sell = self.A[i] * ((p_own / floor) ** q_own - 1.0) if floor < p_own else 0.0
            # most TAO the target takes before its price reaches the ceiling, in own alpha
            room_tao = self.T[j] * ((ceil / p_tgt) ** (1.0 - q_tgt) - 1.0) if ceil > p_tgt else 0.0
            sell = min(amount, max_sell, room_tao / p_own)
            if sell <= 0:
                continue
            tao = self._sell(i, sell, self.fee[i])
            bought = self._buy(j, tao, self.fee[j])
            self.burned[j] += bought
            self.unconverted[key] = amount - sell

    def prices(self) -> dict[int, float]:
        return {n: self.price(self.idx[n]) for n in self.netuids}


def run(snap: dict, horizons: list[int], step: int = 1, **kw) -> dict:
    """Run to the longest horizon; returns {horizon_blocks: {netuid: price}} plus start."""
    sim = Sim(snap, **kw)
    out = {0: sim.prices()}
    todo = sorted(set(horizons))
    done = 0
    for h in todo:
        while done < h:
            k = min(step, h - done)
            sim.step(k)
            done += k
        out[h] = sim.prices()
    return {"prices": out, "root_sold_tao": sim.sold_root_tao / E9, "miner_sold_tao": sim.sold_miner_tao / E9}
