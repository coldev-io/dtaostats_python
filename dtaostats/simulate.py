"""No-trade simulation of the coinbase, vectorised over subnets.

One step advances ``step`` blocks at once (``step=1`` follows the chain block
by block). The per-block logic mirrors subtensor's ``block_step`` (spec 497,
see docs/model.md for the derivation and source references):

1. TAO block emission from total issuance (log2 halving).
2. Emission shares: moving prices of the emitting subnets, scaled by
   (1 - MinerBurned), passed through the Hill emission gate (bar recomputed
   every 360 blocks), with emission-disabled subnets' share redistributed.
3. Per subnet: alpha emission from alpha issuance; TAO and alpha injection,
   with alpha injection capped at root_prop × alpha emission; the remaining
   TAO is a chain buy (fee-free swap into protocol-owned alpha).
4. Injection keeps the spot price and moves the balancer weights; amounts
   that would push the weights outside [0.01, 0.99] wait in reservoirs.
5. Alpha out split by the subnet's emission weights; root's cut is recycled
   when the moving prices sum to 1 or less; miner incentive withheld by the
   owner (MinerBurned) is burned or recycled.
6. Gamma emission is sold on the source subnet and buys (and burns) alpha on
   the target subnets.
7. Moving price EMA (clamped at 1 τ/α, on the I96F32 grid).

Within a step, amounts are applied as single swaps of the step total. Epoch
timing is smoothed: withheld miner incentive, gamma conversions and sales
flow every step instead of in bursts at each subnet's epoch. In both
scenarios root dividends, while root is paid, are claimed and sold as they
accrue (``root_sell_share``) and the TAO is restaked on root, as on the
current site; ``miners_sell`` also sells the miners' liquid incentive.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .chain import (
    ALPHA_HALVING_SUPPLY,
    BLOCKS_PER_DAY,
    DEFAULT_VALIDATOR_SHARE,
    EMISSION_BAR_UPDATE_INTERVAL,
    MAX_QUOTE_WEIGHT,
    MIN_QUOTE_WEIGHT,
    TOTAL_SUPPLY,
    Snapshot,
)

GRID = 2.0**32  # SubnetMovingPrice is I96F32: 32 fractional bits

# Both scenarios: no user trades; the chain moves pools (chain buys, gamma)
# and root dividends are claimed and sold as they accrue.
# miners_hold: miners keep their incentive (the site's price drops).
# miners_sell: miners also sell all their liquid incentive (the site's 4w est).
SCENARIOS = ("miners_hold", "miners_sell")


def halving_emission(issuance, supply: float, base: float = 1.0):
    """Block emission for an issuance: base / 2**floor(log2(1/(1 - I/supply)))."""
    issuance = np.asarray(issuance, dtype=float)
    frac = np.clip(issuance / supply, 0.0, 1.0)
    with np.errstate(divide="ignore"):
        k = np.floor(np.log2(1.0 / np.maximum(1.0 - frac, 1e-300)))
    out = base / np.power(2.0, k)
    return np.where(frac >= 1.0, 0.0, out)


def spot(y, x, wq):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(x > 0, (1 - wq) / wq * y / x, 0.0)


def buy(y, x, wq, tao):
    """Fee-free TAO -> alpha swap on a balancer pool; returns alpha out."""
    with np.errstate(divide="ignore", invalid="ignore"):
        out = x * (1 - np.power(y / (y + tao), wq / (1 - wq)))
    return np.where((tao > 0) & (y > 0), out, 0.0)


def sell(y, x, wq, alpha):
    """Fee-free alpha -> TAO swap on a balancer pool; returns TAO out."""
    with np.errstate(divide="ignore", invalid="ignore"):
        out = y * (1 - np.power(x / (x + alpha), (1 - wq) / wq))
    return np.where((alpha > 0) & (x > 0), out, 0.0)


def gate(shares, theta: float, h: float):
    """Hill gate s / (1 + (theta/s)^h), renormalised; no-op for theta <= 0."""
    if theta <= 0:
        return shares
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        gated = np.where(shares > 0, shares / (1 + np.power(theta / shares, h)), 0.0)
    total = gated.sum()
    return gated / total if total > 0 else shares


def gate_bar(shares, rank: int, quantile: float) -> float:
    """Emission bar: the rank-th largest positive share, or the q-mass crossing."""
    ordered = np.sort(shares)[::-1]
    positive = ordered[ordered > 0]
    if rank > 0:
        if positive.size == 0:
            return 0.0
        return float(positive[rank - 1] if positive.size >= rank else positive[-1])
    cumulative = np.cumsum(ordered)
    idx = int(np.searchsorted(cumulative, quantile))
    return float(ordered[min(idx, ordered.size - 1)]) if ordered.size else 0.0


@dataclass
class Trace:
    """What a run records at each sample block (arrays are per subnet)."""
    blocks: list[int] = field(default_factory=list)
    price: list[np.ndarray] = field(default_factory=list)
    # log growth of one alpha staked on the subnet: Σ log(1 + dividends / staked)
    staker_growth: list[np.ndarray] = field(default_factory=list)
    tao_in: list[np.ndarray] = field(default_factory=list)
    alpha_in: list[np.ndarray] = field(default_factory=list)
    quote_weight: list[np.ndarray] = field(default_factory=list)
    free_alpha: list[np.ndarray] = field(default_factory=list)   # held minus protocol alpha


@dataclass
class FirstBlock:
    """Per-block flows of the first simulated block (for the footer and verify)."""
    emission: float = 0.0
    tao_emission: np.ndarray | None = None      # TAO share per subnet
    tao_active: np.ndarray | None = None        # TAO injected into the pool
    alpha_active: np.ndarray | None = None      # alpha injected into the pool
    excess_tao: np.ndarray | None = None        # chain buy TAO
    alpha_emission: np.ndarray | None = None
    root_alpha: np.ndarray | None = None
    burned_alpha: np.ndarray | None = None      # burned + recycled, per block
    staker_alpha: np.ndarray | None = None      # α per block to alpha stakers
    root_paid: bool = True
    gate_bar: float = 0.0
    moving_price: np.ndarray | None = None      # after the block's EMA update


class Simulator:
    """Holds the state arrays; ``run`` advances a copy of them."""

    def __init__(self, snap: Snapshot):
        self.snap = snap
        subs = [snap.subnets[n] for n in sorted(snap.subnets)]
        self.netuids = np.array([s.netuid for s in subs])
        self.index = {n: i for i, n in enumerate(self.netuids)}
        f = lambda attr: np.array([getattr(s, attr) for s in subs], dtype=float)  # noqa: E731
        self.state0 = {
            "y": f("tao_in"), "x": f("alpha_in"), "ao": f("alpha_out"),
            "prot": f("alpha_protocol"), "burned": f("alpha_burned"),
            "wq": f("quote_weight"), "rt": f("tao_reservoir"), "ra": f("alpha_reservoir"),
            "m": f("moving_price"),
        }
        self.pending = f("pending")   # epoch pots: inside alpha out, not yet held
        self.emit = np.array([s.emitting for s in subs])
        self.enabled = np.array([s.emission_enabled for s in subs])
        self.dynamic = np.array([s.mechanism == 1 for s in subs])
        self.started = np.array([s.first_emission_block is not None for s in subs])
        self.first_emission = np.array([s.first_emission_block or 0 for s in subs], dtype=float)
        self.ema_halving = f("ema_halving_blocks")
        self.miner_burned = np.minimum(f("miner_burned"), 1.0)
        w = np.array([s.weights for s in subs], dtype=float)
        self.w_burn, self.w_recycle, self.w_owner, self.w_val, self.w_miner = w.T
        self.recycle_owner = np.array([s.recycle_owner_incentive for s in subs])
        self.gamma_share = np.array([sum(sh for _, sh in s.gamma) for s in subs])
        # Gamma routes whose target accepts conversions, as parallel arrays.
        routes = [
            (self.index[s.netuid], self.index[t], share)
            for s in subs for t, share in s.gamma
            if snap.gamma_enabled and t in self.index and snap.subnets[t].gamma_enabled
        ]
        self.g_src = np.array([r[0] for r in routes], dtype=int)
        self.g_tgt = np.array([r[1] for r in routes], dtype=int)
        self.g_share = np.array([r[2] for r in routes], dtype=float)

    # ------------------------------------------------------------------ run --

    def run(self, horizon: int, step: int = 20, samples: tuple[int, ...] = (),
            scenario: str = "miners_hold", root_sell_share: float = 1.0,
            step_long: int | None = None) -> tuple[Trace, FirstBlock]:
        """Project ``horizon`` blocks in steps of ``step`` blocks for the first
        day and of ``step_long`` (default: ``step``) after it; sample points are
        always hit exactly."""
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}")
        step_long = step if step_long is None else step_long
        snap = self.snap
        st = {k: v.copy() for k, v in self.state0.items()}
        y, x, ao, prot, burned = st["y"], st["x"], st["ao"], st["prot"], st["burned"]
        wq, rt, ra, m = st["wq"], st["rt"], st["ra"], st["m"]
        issuance = snap.total_issuance
        theta = snap.gate_bar
        rw = snap.root_stake * snap.tao_weight          # weighted root stake
        emit, enabled = self.emit, self.enabled
        any_disabled = bool(np.any(emit & ~enabled))

        trace = Trace()
        growth = np.zeros_like(y)
        wanted = sorted(set(samples))
        first = FirstBlock()

        def record(block_offset: int):
            trace.blocks.append(block_offset)
            trace.price.append(spot(y, x, wq))
            trace.staker_growth.append(growth.copy())
            trace.tao_in.append(y.copy())
            trace.alpha_in.append(x.copy())
            trace.quote_weight.append(wq.copy())
            trace.free_alpha.append(ao - burned - prot - self.pending)

        if 0 in wanted:
            record(0)
        done = 0
        block = snap.block
        while done < horizon:
            k = min(step, BLOCKS_PER_DAY - done) if done < BLOCKS_PER_DAY else step_long
            k = min([k, horizon - done] + [s - done for s in wanted if s > done])
            # 1. TAO emission
            E = float(halving_emission(issuance, TOTAL_SUPPLY))
            issuance += E * k
            # 2. shares
            m_emit = np.where(emit, m, 0.0)
            total_m = m_emit.sum()
            shares = m_emit / total_m if total_m > 0 else m_emit
            scaled = shares * (1 - self.miner_burned)
            z = scaled.sum()
            scaled = scaled / z if z > 0 else shares
            crosses_bar = (block + k) // EMISSION_BAR_UPDATE_INTERVAL > block // EMISSION_BAR_UPDATE_INTERVAL
            if theta <= 0 or crosses_bar:
                new_theta = gate_bar(scaled[emit], snap.gate_rank, snap.gate_quantile)
                if new_theta > 0:
                    theta = new_theta
            g = gate(scaled, theta, snap.gate_exponent)
            if any_disabled:
                ze = g[enabled].sum()
                g = np.where(enabled, g / ze, 0.0) if ze > 0 else np.zeros_like(g)
            tao = E * g
            root_paid = total_m > 1.0
            # 3. terms (block-start state)
            issuance_a = x + ao + ra
            ae = np.where(emit, halving_emission(issuance_a, ALPHA_HALVING_SUPPLY), 0.0)
            p = spot(y, x, wq)
            rp = np.where(rw + issuance_a > 0, rw / (rw + issuance_a), 0.0)
            with np.errstate(divide="ignore", invalid="ignore"):
                ain = np.where(p > 0, tao / p, 0.0)
            cap = rp * ae
            capped = ain > cap
            ain = np.where(capped, cap, ain)
            tin = np.where(capped, ain * p, tao)
            excess = tao - tin
            # 3b. chain buy
            bought = buy(y, x, wq, excess * k)
            ok = bought > 0
            y += np.where(ok, excess * k, 0.0)
            x -= bought
            ao += bought
            prot += bought
            # 4. injection (price neutral, may park in reservoirs)
            pt, pa = rt + tin * k, ra + ain * k
            active_t, active_a = self._inject(y, x, wq, pt, pa)
            rt[:] = pt - active_t
            ra[:] = pa - active_a
            y += active_t
            x += active_a
            # 5. alpha out split
            ao += ae * k
            burned += ae * self.w_burn * k
            ao -= ae * self.w_recycle * k
            issuance_a = x + ao + ra
            rp2 = np.where(rw + issuance_a > 0, rw / (rw + issuance_a), 0.0)
            vslot = ae * self.w_val
            root_a = np.minimum(ae * np.minimum(DEFAULT_VALIDATOR_SHARE * rp2, self.w_val), vslot)
            if not root_paid:
                ao -= root_a * k
            # Alpha dividends go to all alpha stake (holders' alpha, protocol
            # alpha excluded); a staker's alpha compounds with them.
            staker = vslot - root_a
            staked = np.maximum(ao - burned - prot - self.pending, 1e-9)
            growth += np.log1p(staker * k / staked)
            withheld = ae * self.w_miner * self.miner_burned
            ao -= np.where(self.recycle_owner, withheld * k, 0.0)
            burned += np.where(self.recycle_owner, 0.0, withheld * k)
            # Root dividends are claimed and sold, and the TAO is restaked on
            # root; in miners_sell miners also sell their liquid incentive.
            root_sold = root_a * k * root_sell_share if root_paid else np.zeros_like(root_a)
            sold = root_sold
            if scenario == "miners_sell":
                sold = sold + ae * self.w_miner * (1 - self.miner_burned) * k
            if np.any(sold > 0):
                out = sell(y, x, wq, sold)
                with np.errstate(divide="ignore", invalid="ignore"):
                    root_tao = np.where(sold > 0, out * root_sold / sold, 0.0)
                y -= out
                x += sold
                ao -= sold
                rw += float(root_tao.sum()) * snap.tao_weight
            # 6. gamma: each source sells its gamma alpha once, the TAO is
            # split over its routes and buys (then burns) alpha on the targets.
            if self.g_src.size:
                n = y.size
                route_alpha = ae[self.g_src] * self.g_share * k
                src_alpha = np.bincount(self.g_src, route_alpha, minlength=n)
                src_tao = sell(y, x, wq, src_alpha)
                y -= src_tao
                x += src_alpha
                ao -= src_alpha
                with np.errstate(divide="ignore", invalid="ignore"):
                    part = np.where(src_alpha[self.g_src] > 0, route_alpha / src_alpha[self.g_src], 0.0)
                tgt_tao = np.bincount(self.g_tgt, src_tao[self.g_src] * part, minlength=n)
                got = buy(y, x, wq, tgt_tao)
                y += np.where(got > 0, tgt_tao, 0.0)
                x -= got
                ao += got
                burned += got
            # 7. moving price EMA (all started dynamic subnets)
            p_now = spot(y, x, wq)
            since = (block + k / 2) - (self.first_emission - 1)
            a = snap.moving_alpha * since / (since + self.ema_halving)
            target = np.minimum(p_now, 1.0)
            m_new = target + (m - target) * np.power(1 - a, k)
            m_new = np.where(m_new >= m, np.floor(m_new * GRID), np.ceil(m_new * GRID)) / GRID
            m[:] = np.where(self.started & self.dynamic, m_new, m)

            if done == 0:
                first = FirstBlock(
                    emission=E, tao_emission=tao, tao_active=active_t / k, alpha_active=active_a / k,
                    excess_tao=np.where(ok, excess, 0.0), alpha_emission=ae, root_alpha=root_a,
                    burned_alpha=ae * (self.w_burn + self.w_recycle) + withheld
                    + (0 if root_paid else root_a),
                    staker_alpha=staker, root_paid=root_paid, gate_bar=theta,
                    moving_price=m.copy(),
                )
            done += k
            block += k
            for s in wanted:
                if done - k < s <= done:
                    record(s)
        return trace, first

    @staticmethod
    def _inject(y, x, wq, pt, pa):
        """Amounts of TAO / alpha that can become price-active (balancer.rs)."""
        def weight_after(dt, da):
            q1 = (1 - wq) * y * (x + da)
            q2 = wq * x * (y + dt)
            with np.errstate(divide="ignore", invalid="ignore"):
                w = np.where(q1 + q2 > 0, q2 / (q1 + q2), 0.5)
            return w, (w >= MIN_QUOTE_WEIGHT) & (w <= MAX_QUOTE_WEIGHT)

        zero = np.zeros_like(y)
        w_both, ok_both = weight_after(pt, pa)
        w_alpha, ok_alpha = weight_after(zero, pa)
        w_tao, ok_tao = weight_after(pt, zero)
        active_t = np.where(ok_both, pt, np.where(ok_alpha, 0.0, np.where(ok_tao, pt, 0.0)))
        active_a = np.where(ok_both, pa, np.where(ok_alpha, pa, 0.0))
        wq[:] = np.where(ok_both, w_both,
                         np.where(ok_alpha, w_alpha, np.where(ok_tao, w_tao, wq)))
        return active_t, active_a


DAY = BLOCKS_PER_DAY


def horizons(days) -> dict[str, int]:
    """Horizons in days as report keys -> blocks. 1, 7 and 28 days keep the
    names the page reads (``day``, ``week``, ``four_weeks``); others are ``<n>d``."""
    names = {1: "day", 7: "week", 28: "four_weeks"}
    return {names.get(d, f"{d}d"): d * DAY for d in sorted(set(days)) if d > 0}


HORIZONS = horizons((1, 7, 28))
