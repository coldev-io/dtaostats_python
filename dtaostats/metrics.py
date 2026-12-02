"""Every output column for every subnet, from one decoded snapshot.

Notation: T = τ in the pool, A = α in the pool, H = α held (staked + protocol), P = protocol α.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import emission as em
from .model import Snapshot, Subnet
from .simulate import BLOCKS_PER_DAY, gamma_tao, price_drops

DTAO_START = 4_920_350   # dTAO launch; older subnets show this as their registration block
TH = 3000                # τ scenario size behind the TH... abought columns (kept from the old script)


@dataclass
class Row:
    s: Subnet
    values: dict = field(default_factory=dict)  # CSV column -> value
    moving_price: float = 0.0
    dereg: str = ""


@dataclass
class Totals:
    emission: float        # τ per block emitted to subnets
    root_selling: float    # τ per block of root dividend α, valued at the spot price (τ/α), if sold
    burned_as_alpha: float  # τ per block of α burned or recycled: eTAO burn/recycle slots and withheld miner α
    #                         at the spot price, plus gamma buys at the selling subnet's Balancer pool price


def div(a: float, b: float) -> float:
    """a/b, or 0 for an empty pool or stake (a subnet in its first blocks)."""
    return a / b if b else 0.0


def listed(snap: Snapshot) -> list[int]:
    """Subnets shown: every added subnet that has started emitting (the old script's 128 of 132)."""
    return sorted(n for n, s in snap.subnets.items() if s.first_emission is not None and s.alpha_in > 0)


def dereg_candidate(snap: Snapshot) -> int | None:
    """get_network_to_prune: lowest EMA price among non-immune subnets; ties go to the oldest."""
    best = None
    for n, s in snap.subnets.items():
        if snap.block < s.registered_at + snap.immunity_period:
            continue
        key = (em.moving_price(s), s.registered_at)
        if best is None or key < best[0]:
            best = (key, n)
    return best[1] if best else None


def yield_per_day(snap: Snapshot, s: Subnet) -> float:
    """Validator slot minus root's cut, per staked α, per day, in percent."""
    if not s.staked:
        return 0.0
    to_stakers = s.alpha_out_emission * (s.weights[3] - em.root_share(snap, s))
    return 100 * BLOCKS_PER_DAY * to_stakers / s.staked


def scenario(s: Subnet) -> dict:
    """The old script's TH scenario columns that have a known closed form."""
    th0f = div(TH, s.tao)
    phi = min(0.05, th0f)
    stakef = th0f - phi if th0f > phi else 0
    x1 = 1 / (1 + stakef / (1 - phi) ** 2)
    x2 = 1 + x1 * (1 / (1 - phi) ** 2 - 1)
    return {
        "TH": TH, "TH0f": th0f, "w2": s.quote_weight, "X1": x1, "X2": x2, "stakef": stakef,
        "phi": phi, "adebt": phi * s.alpha_in, "abought": s.alpha_in * x1 * (1 - 1 / x2),
    }


def compute(snap: Snapshot, step: int = 20) -> tuple[list[Row], Totals]:
    netuids = listed(snap)
    root_sells = em.root_sells(snap)
    drops = price_drops(snap, netuids, root_sells, step)
    victim = dereg_candidate(snap)

    rows = []
    for n in netuids:
        s = snap.subnets[n]
        T, A, H, P = s.tao, s.alpha_in, s.held, s.protocol
        price = s.spot_price
        locked = div(T * A, A + H - P)
        low = div(locked, A + H - P)
        legacy = s.registered_at <= snap.refund_block
        liq = div(T, H) if legacy else div(T, A + H)
        y_day = yield_per_day(snap, s)
        y_4w = 28 * y_day
        d1, d7, d28 = drops[n].root
        est_d28 = drops[n].root_and_miners[2]
        v = {
            "sn": n,
            "registered_at": max(s.registered_at, DTAO_START),
            "price": price,
            "low_price": low,
            "low_price/price%": div(100 * low, price),
            "eq_price": div(T * A, ((A + H) / 2) ** 2),
            "tao_in": T,
            "alpha_in": A,
            "alpha_out": s.alpha_out,
            "alpha_held": H,
            "alpha_protocol": P,
            "alpha_burned": s.alpha_burned,
            "alpha_in/alpha_held": div(A, H),
            "alpha_burned%": div(100 * s.alpha_burned, s.alpha_out),
            "tao_locked": locked,
            "tao_dereg_excess": T * div(A - H, A + H) ** 2 if A > H else 0,
            "liq_price": liq,
            "liq_price/price%": div(100 * liq, price),
            "root_prop": s.root_prop,
            "yield_per_day%": y_day,
            "yield_per_week%": 7 * y_day,
            "yield_per_4week%": y_4w,
            "yield_per_year%": 365.25 * y_day,
            "price_drop_one_day%": d1,
            "price_drop_one_week%": d7,
            "price_drop_four_weeks%": d28,
            "net_yield_per_4week%": 100 * ((1 + y_4w / 100) * (1 - d28 / 100) - 1),
            "miner_burn": 100 * min(s.miner_burned, 1.0),
            "est_yield_per_4week%": 100 * ((1 + y_4w / 100) * (1 - est_d28 / 100) - 1),
            **scenario(s),
        }
        rows.append(Row(s, v, em.moving_price(s), "now" if n == victim else ""))
    rows.sort(key=lambda r: r.values["price"])

    alpha_value = lambda s, share: s.alpha_out_emission * share * s.spot_price
    totals = Totals(
        emission=em.emission_for_issuance(snap.total_issuance),
        root_selling=sum(alpha_value(r.s, em.root_share(snap, r.s)) for r in rows) if root_sells else 0.0,
        burned_as_alpha=sum(
            alpha_value(r.s, r.s.weights[0] + r.s.weights[1] + r.s.weights[4] * min(r.s.miner_burned, 1.0))
            for r in rows
        ) + sum(gamma_tao(snap).values()),
    )
    return rows, totals
