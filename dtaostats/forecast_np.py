"""Vectorized forecast: every scenario and every subnet stepped together with numpy.

State arrays have shape (scenarios, subnets). The rules are those of `forecast.py` (the
spec-498 block hook in floating point, checked against the exact integer model in
`tests/test_forecast_np.py`); a scenario only decides who sells what:

  root    share of root's dividend alpha sold when it is paid
  miner   share of the miners' paid incentive sold
  staker  share of the validators' and nominators' alpha dividends sold

Sales happen at the subnet's epoch, when the chain pays them, or, with
`sell_timing="block"`, every block as the alpha accrues (dtaostats.io's old assumption).
Root alpha is sold fee-free (a root claim is); miners and stakers pay the swap fee.
"""
from __future__ import annotations

import math

import numpy as np

from .exact import EMISSION_BAR_UPDATE_INTERVAL

U64 = float(1 << 64)
U32 = float(1 << 32)
PERQ = 1e18
FAST_W = 0.6931471805599453 / 600
W = float((1 << 64) - 1)
DEFAULT_V = ((1 << 64) - 1 - (11_796 * ((1 << 64) - 1)) // 65_535) // 2 / ((1 << 64) - 1)
GAMMA_SLIPPAGE = 0.02


def emission_for_issuance(issuance) -> np.ndarray:
    """1e9 rao a block, halved for every halving of the remaining supply (vectorized)."""
    iss = np.asarray(issuance, dtype=float)
    ratio = iss / 21e15
    with np.errstate(divide="ignore", invalid="ignore"):
        k = np.floor(np.log2(1.0 / (1.0 - ratio)) + 1e-15)
    k = np.where(np.isfinite(k), np.maximum(k, 0), 64)
    out = 1e9 / np.exp2(k)
    return np.where(ratio >= 1, 0.0, out)


class Scenario:
    def __init__(self, name: str, root: float = 1.0, miner: float = 0.0, staker: float = 0.0):
        self.name, self.root, self.miner, self.staker = name, root, miner, staker

    def __repr__(self):
        return f"{self.name}:{self.root:g}:{self.miner:g}:{self.staker:g}"


class NpSim:
    def __init__(self, snap: dict, scenarios: list[Scenario], sell_timing: str = "epoch",
                 feed_tao_usd: bool = True, epoch_effects: bool = True):
        g = snap["globals"]
        subs = snap["subnets"]
        self.block = snap["block"]
        self.issuance = float(g["total_issuance"])
        tw = g["tao_weight"] / ((1 << 64) - 1)
        self.x_root = (float(subs[0]["tao_in"]) if 0 in subs else 0.0) * tw
        self.rank = g["bar_rank"]
        self.h = g["gate_exponent"] / U64
        self.quantile = g["bar_quantile"] / U64
        self.moving_alpha = g["moving_alpha"] / U32
        self.sell_timing = sell_timing
        self.gamma_ok = g.get("gamma_enabled", True) and feed_tao_usd
        self.epoch_effects = epoch_effects
        self.scenarios = scenarios
        S = len(scenarios)
        self.netuids = sorted(n for n in subs if n != 0)
        self.idx = {n: i for i, n in enumerate(self.netuids)}
        ns = [subs[n] for n in self.netuids]
        N = len(ns)

        def col(f, dtype=float):
            return np.array([f(s) for s in ns], dtype=dtype)

        def grid(f):
            return np.tile(col(f), (S, 1))

        self.T = grid(lambda s: s["tao_in"])
        self.A = grid(lambda s: s["alpha_in"])
        self.O = grid(lambda s: s["alpha_out"])
        self.P = grid(lambda s: s["protocol_alpha"])
        self.res_a = col(lambda s: s["alpha_reservoir"])
        self.q = grid(lambda s: s["balancer_quote"] / PERQ)
        self.dyn = col(lambda s: s["mechanism"] == 1, bool)
        self.m = grid(lambda s: max(s["moving_price"], 0) / U32 if s["mechanism"] == 1 else 1.0)
        fast = col(lambda s: -1.0 if s["fast_price"] is None else s["fast_price"] / U64)
        self.fast = np.tile(fast, (S, 1))
        self.gprice = grid(lambda s: s["gamma_price"] / U64)
        self.started = col(lambda s: s["first_emission"] is not None, bool)
        self.start_call = col(lambda s: (s["first_emission"] or 1) - 1)
        self.halving = col(lambda s: s["ema_halving"])
        self.emit = col(lambda s: s["first_emission"] is not None and s["subtoken"] and s["reg_allowed"], bool)
        self.enabled = col(lambda s: s["emission_enabled"], bool)
        self.bf = col(lambda s: min(s["miner_burned"] / U32, 1.0))
        ew = [list(s["emission_weights"]) + [0] * 5 for s in ns]
        self.w_burn = np.array([e[0] / W for e in ew])
        self.w_rec = np.array([e[1] / W for e in ew])
        self.w_val = np.array([e[3] / W for e in ew])
        self.w_miner = np.array([e[4] / W for e in ew])
        self.gamma = [[(t, v / W) for t, v in s["gamma_shares"]] for s in ns]
        self.g_sum = np.array([sum(v for _, v in gs) for gs in self.gamma])
        self.gamma_enabled = col(lambda s: s["gamma_enabled"], bool)
        self.recycle = col(lambda s: s["recycle_or_burn"] == 1, bool)
        self.fee = col(lambda s: s["fee_rate"] / 65535.0)
        self.tempo = col(lambda s: s["tempo"], np.int64)
        self.last_epoch = col(lambda s: s["last_epoch"], np.int64)
        self.pend_miner = grid(lambda s: s["pending_server"])
        self.pend_root = grid(lambda s: s["pending_root"])
        self.pend_val = grid(lambda s: s["pending_validator"])
        self.pend_gamma = grid(lambda s: s["pending_gamma"])
        self.unconverted: dict[tuple[int, int], np.ndarray] = {
            (self.idx[n], int(t)): np.full(S, float(v)) for n in self.netuids
            for t, v in subs[n].get("unconverted", {}).items()}
        self.burned = np.zeros((S, N))
        self.bar = np.full(S, g["gate_bar"] / U64)
        self.sold_tao = {k: np.zeros(S) for k in ("root", "miner", "staker")}
        self.root_share = np.array([s.root for s in scenarios])
        self.miner_share = np.array([s.miner for s in scenarios])
        self.staker_share = np.array([s.staker for s in scenarios])

    # -- pool math (balancer), vectorized over scenarios for one subnet --------------------
    def prices(self) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            p = (1.0 - self.q) / self.q * self.T / self.A
        p = np.where(self.A > 0, p, 0.0)
        return np.where(self.dyn, p, 1.0)

    def _buy(self, i: int, tao: np.ndarray, fee: float = 0.0) -> np.ndarray:
        dy = np.maximum(tao, 0.0) * (1.0 - fee)
        T, A, q = self.T[:, i], self.A[:, i], self.q[:, i]
        with np.errstate(divide="ignore", invalid="ignore"):
            dx = A * -np.expm1(q / (1.0 - q) * np.log(T / (T + dy)))
        dx = np.where((dy > 0) & (A > 0), dx, 0.0)
        self.T[:, i] = T + np.where(dx > 0, dy, 0.0)
        self.A[:, i] = A - dx
        self.O[:, i] += dx
        return dx

    def _sell(self, i: int, alpha: np.ndarray, fee: float = 0.0) -> np.ndarray:
        """The fee alpha is sold fee-free for the block author: all alpha enters the pool."""
        alpha = np.maximum(alpha, 0.0)
        T, A, q = self.T[:, i], self.A[:, i], self.q[:, i]
        with np.errstate(divide="ignore", invalid="ignore"):
            dy = T * -np.expm1((1.0 - q) / q * np.log(A / (A + alpha)))
        dy = np.where((alpha > 0) & (T > 0), dy, 0.0)
        alpha = np.where(dy > 0, alpha, 0.0)
        self.T[:, i] = T - dy
        self.A[:, i] = A + alpha
        self.O[:, i] -= alpha
        return dy * (1.0 - fee)

    # -- emission shares -----------------------------------------------------------------------
    def shares(self, block: int) -> np.ndarray:
        mp = np.where(self.emit, self.m, 0.0)
        tot = mp.sum(axis=1, keepdims=True)
        sh = np.divide(mp, tot, out=np.zeros_like(mp), where=tot > 0)
        wt = sh * (1.0 - self.bf)
        tw = wt.sum(axis=1, keepdims=True)
        sh = np.where(tw > 0, np.divide(wt, tw, out=np.zeros_like(wt), where=tw > 0), sh)
        if block % EMISSION_BAR_UPDATE_INTERVAL == 0 or (self.bar <= 0).any():
            srt = -np.sort(-np.where(self.emit, sh, 0.0), axis=1)
            npos = (srt > 0).sum(axis=1)
            if self.rank > 0:
                pick = np.where(npos >= self.rank, self.rank - 1, np.maximum(npos - 1, 0))
                theta = srt[np.arange(len(srt)), pick]
            else:
                cum = np.cumsum(srt, axis=1)
                pick = np.minimum((cum < self.quantile).sum(axis=1), srt.shape[1] - 1)
                theta = srt[np.arange(len(srt)), pick]
            self.bar = np.where(theta > 0, theta, self.bar)
        th = self.bar[:, None]
        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            gated = np.where(sh > 0, sh / (1.0 + (th / sh) ** self.h), 0.0)
        gated = np.where(th > 0, gated, sh)
        t2 = gated.sum(axis=1, keepdims=True)
        sh = np.where(t2 > 0, np.divide(gated, t2, out=np.zeros_like(gated), where=t2 > 0), sh)
        if not self.enabled[self.emit].all():
            en = self.enabled & self.emit
            es = np.where(en, sh, 0.0).sum(axis=1, keepdims=True)
            sh = np.where(en, np.divide(sh, es, out=np.zeros_like(sh), where=es > 0), 0.0)
        return sh

    # -- one step of k blocks -------------------------------------------------------------------
    def step(self, k: int = 1) -> None:
        block = self.block + 1
        last = block + k - 1
        tao_em = float(emission_for_issuance(self.issuance))
        self.issuance += tao_em * k
        sh = self.shares(block)
        root_sells = (np.where(self.emit, self.m, 0.0).sum(axis=1) > 1.0)[:, None]
        e = self.emit
        iss = self.A + self.O + self.res_a
        a_em = np.where(e, emission_for_issuance(iss) * k, 0.0)
        x = self.x_root
        rp = x / (x + iss)
        p = self.prices()
        t_em = tao_em * sh * k
        with np.errstate(divide="ignore", invalid="ignore"):
            a_in = np.where(p > 0, t_em / p, 0.0)
        cap = rp * a_em
        capped = a_in > cap
        t_in = np.where(capped, cap * p, t_em)
        a_in = np.where(capped, cap, a_in)
        excess = np.where(e, t_em - t_in, 0.0)
        # chain buys (no fee)
        T, A, q = self.T, self.A, self.q
        with np.errstate(divide="ignore", invalid="ignore"):
            dx = A * -np.expm1(q / (1.0 - q) * np.log(T / (T + excess)))
        dx = np.where(excess > 0, dx, 0.0)
        T = T + excess
        A = A - dx
        self.O += dx
        self.P += dx
        # injection: the weight moves so that the price stays
        nt, na = T + np.where(e, t_in, 0.0), A + np.where(e, a_in, 0.0)
        q1 = (1.0 - q) * T * na
        q2 = q * A * nt
        qs = q1 + q2
        self.q = np.where(e & (qs > 0), np.divide(q2, qs, out=np.zeros_like(q2), where=qs > 0), q)
        self.T, self.A = nt, na
        # alpha emission split
        self.O += a_em
        self.burned += a_em * self.w_burn
        self.O -= a_em * self.w_rec
        iss2 = self.A + self.O + self.res_a
        rshare = np.minimum(DEFAULT_V * x / (x + iss2), self.w_val)
        root_alpha = a_em * rshare
        self.pend_miner += a_em * self.w_miner
        self.pend_val += a_em * self.w_val - root_alpha
        self.pend_gamma += a_em * self.g_sum
        self.pend_root += np.where(root_sells, root_alpha, 0.0)
        self.O -= np.where(root_sells, 0.0, root_alpha)
        if self.sell_timing == "block":
            self._sell_accrued(np.nonzero(e)[0], epoch=False)
        due = np.nonzero((self.tempo > 0) & (last - self.last_epoch >= self.tempo))[0]
        if len(due):
            self.last_epoch[due] = last
            if self.epoch_effects:
                self._epochs(due)
        self._moving_prices(block, last)
        self.block = last

    def _sell_accrued(self, idx, epoch: bool) -> None:
        for i in idx:
            fee = self.fee[i]
            r = self.pend_root[:, i] * self.root_share
            if r.any():
                self.sold_tao["root"] += self._sell(i, r)
                self.pend_root[:, i] -= r
            if not epoch:
                continue  # miners and stakers are paid at the epoch only
            miner = self.pend_miner[:, i]
            withheld = miner * self.bf[i]
            if self.recycle[i]:
                self.O[:, i] -= withheld
            else:
                self.burned[:, i] += withheld
            sm = (miner - withheld) * self.miner_share
            if sm.any():
                self.sold_tao["miner"] += self._sell(i, sm, fee)
            sv = self.pend_val[:, i] * self.staker_share
            if sv.any():
                self.sold_tao["staker"] += self._sell(i, sv, fee)
            self.pend_miner[:, i] = 0.0
            self.pend_val[:, i] = 0.0
            self.pend_root[:, i] = 0.0  # what is left is held (or staked) by root

    def _epochs(self, due) -> None:
        self._sell_accrued(due, epoch=True)
        if self.gamma_ok:
            for i in due:
                if self.gamma[i]:
                    self._gamma(i)

    def _gamma(self, i: int) -> None:
        pending = self.pend_gamma[:, i].copy()
        total = self.g_sum[i]
        if total <= 0:
            return
        self.pend_gamma[:, i] = 0.0
        S = len(self.scenarios)
        for target, share in self.gamma[i]:
            key = (i, target)
            amount = self.unconverted.get(key, np.zeros(S)) + pending * share / total
            self.unconverted[key] = amount
            j = self.idx.get(target)
            if j is None or not self.gamma_enabled[j]:
                continue
            p = self.prices()
            p_own, p_tgt = p[:, i], p[:, j]
            ok = (p_own > 0) & (p_tgt > 0) & (amount > 0)
            if not ok.any():
                continue
            f_own = np.where(self.fast[:, i] > 0, self.fast[:, i], p_own)
            f_tgt = np.where(self.fast[:, j] > 0, self.fast[:, j], p_tgt)
            floor = (1 - GAMMA_SLIPPAGE) * np.maximum(f_own, p_own)
            ceil = (1 + GAMMA_SLIPPAGE) * np.minimum(f_tgt, p_tgt)
            with np.errstate(divide="ignore", invalid="ignore"):
                max_sell = np.where(floor < p_own, self.A[:, i] * ((p_own / floor) ** self.q[:, i] - 1.0), 0.0)
                room = np.where(ceil > p_tgt, self.T[:, j] * ((ceil / p_tgt) ** (1.0 - self.q[:, j]) - 1.0), 0.0)
                sell = np.where(ok, np.minimum(np.minimum(amount, max_sell), room / p_own), 0.0)
            sell = np.maximum(np.nan_to_num(sell), 0.0)
            tao = self._sell(i, sell, self.fee[i])
            self.burned[:, j] += self._buy(j, tao, self.fee[j])
            self.unconverted[key] = amount - sell

    def _moving_prices(self, block: int, last: int) -> None:
        spot = self.prices()
        cap = np.minimum(spot, 1.0)
        upd = self.dyn & self.started
        m = self.m
        for blk in range(block, last + 1):
            b = blk - self.start_call
            a = self.moving_alpha * b / (b + self.halving)
            # stored as I96F32: each block's update is floored to 2^-32
            m = np.where(upd, np.floor((a * cap + (1.0 - a) * m) * U32) / U32, m)
        self.m = m
        k = last - block + 1
        fw = 1.0 - (1.0 - FAST_W) ** k
        f = self.fast
        self.fast = np.where(self.dyn, np.where(f < 0, spot, f + (spot - f) * fw), f)
        gp = self.gprice
        newg = np.where(gp == 0, spot, np.minimum(gp + np.minimum(spot - gp, gp) * fw, spot))
        self.gprice = np.where(self.dyn, newg, gp)


def run(snap: dict, horizons: list[int], scenarios: list[Scenario], step: int = 1,
        sell_timing: str = "epoch", **kw) -> dict:
    """{"prices": {horizon: {scenario: {netuid: price}}}, "sold_tao": {scenario: {...}}}"""
    sim = NpSim(snap, scenarios, sell_timing=sell_timing, **kw)

    def snapshot_prices():
        p = sim.prices()
        return {sc.name: {n: float(p[s, sim.idx[n]]) for n in sim.netuids} for s, sc in enumerate(scenarios)}

    out = {0: snapshot_prices()}
    done = 0
    for h in sorted(set(horizons)):
        while done < h:
            k = min(step, h - done)
            sim.step(k)
            done += k
        out[h] = snapshot_prices()
    sold = {sc.name: {k: float(v[s]) / 1e9 for k, v in sim.sold_tao.items()} for s, sc in enumerate(scenarios)}
    return {"prices": out, "sold_tao": sold}


def parse_scenarios(text: str) -> list[Scenario]:
    """'root:1;est:1:1;hold:0' -> scenarios (name:root[:miner[:staker]], shares 0..1)."""
    out = []
    for part in str(text).split(";"):
        part = part.strip()
        if not part:
            continue
        bits = part.split(":")
        name = bits[0].strip()
        if not name or not name.replace("_", "").isalnum():
            raise ValueError(f"bad scenario name {name!r}")
        vals = [float(b) for b in bits[1:4]]
        if any(not (0.0 <= v <= 1.0) or math.isnan(v) for v in vals):
            raise ValueError(f"scenario {name}: shares must be from 0 to 1")
        vals += [0.0] * (3 - len(vals))
        if any(s.name == name for s in out):
            raise ValueError(f"scenario {name} given twice")
        out.append(Scenario(name, *vals))
    if not out:
        raise ValueError("no scenarios")
    return out
