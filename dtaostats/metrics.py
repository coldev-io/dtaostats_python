"""Per-subnet figures from a snapshot and simulated projections.

Field names follow today's dtaostats.csv / dtaostats.json where the meaning is the
same, so existing consumers (the frontend) keep working.
"""
import logging
import time
from dataclasses import dataclass, field

import numpy as np

from .model import Sim, Assumptions, RAO, block_emission

log = logging.getLogger(__name__)

# Default horizons, with the column names today's dtaostats uses for them.
DEFAULT_HORIZONS = (('day', 7200), ('week', 50400), ('4week', 201600))
DROP_NAMES = {'day': 'one_day', 'week': 'one_week', '4week': 'four_weeks'}


@dataclass
class Projection:
    """State of a simulation at each horizon."""
    price: dict = field(default_factory=dict)          # label -> array
    growth: dict = field(default_factory=dict)         # label -> stake growth array
    root_tao: dict = field(default_factory=dict)       # label -> TAO received by root claims
    burned: dict = field(default_factory=dict)         # label -> alpha burned array
    tao_locked: dict = field(default_factory=dict)     # label -> TAO locked array


def tao_locked(sim: Sim) -> np.ndarray:
    """TAO left in the pool if every staker sold all their alpha (protocol alpha stays)."""
    x, y, w2 = sim.x, sim.y, sim.w2
    with np.errstate(divide='ignore', invalid='ignore'):
        return np.where(x > 0, y * (x / (x + sim.staked)) ** ((1 - w2) / w2), y)


# Simulation step (blocks) by distance from the snapshot: fine where the short
# horizons are read, coarse further out. tests/test_accuracy.py compares it with a
# block-by-block run.
DEFAULT_SCHEDULE = ((7200, 4), (50400, 20), (None, 60))


def step_for(offset: int, schedule) -> int:
    for until, step in schedule:
        if until is None or offset < until:
            return step
    return schedule[-1][1]


def project(snap, horizons, schedule, assumptions: Assumptions) -> Projection:
    sim = Sim(snap, assumptions)
    out = Projection()
    root0 = sim.root_tao
    for label, blocks in sorted(horizons, key=lambda h: h[1]):
        end = snap.block + blocks
        while sim.block < end:
            step = step_for(sim.block - snap.block, schedule)
            sim.step(min(step, end - sim.block))
        out.price[label] = sim.price().copy()
        out.growth[label] = sim.stake_growth.copy()
        out.root_tao[label] = sim.root_tao - root0
        out.burned[label] = sim.burned.copy()
        out.tao_locked[label] = tao_locked(sim)
    return out


def _pct(v):
    return None if v is None or not np.isfinite(v) else round(float(v) * 100, 4)


def compute(snap, horizons=DEFAULT_HORIZONS, schedule=DEFAULT_SCHEDULE, root_claim: float = 1.0) -> dict:
    """Snapshot -> {'block', 'time', ..., 'subnets': {netuid: {field: value}}}."""
    with np.errstate(all='ignore'):   # empty pools divide by zero on purpose
        return _compute(snap, horizons, schedule, root_claim)


def _compute(snap, horizons, schedule, root_claim):
    t0 = time.monotonic()
    if snap.globals.get('alpha_staked_backfill'):
        log.warning('TotalAlphaStaked is still being backfilled at block %d: alpha held is incomplete', snap.block)
    base_assumptions = Assumptions(root_claim=root_claim, root_take=snap.root_take)
    sim = Sim(snap, base_assumptions)
    base = project(snap, horizons, schedule, base_assumptions)
    selling = project(snap, horizons, schedule, Assumptions(root_claim=root_claim, root_take=snap.root_take,
                                                        miners_sell=True))
    labels = [label for label, _ in sorted(horizons, key=lambda h: h[1])]
    longest = labels[-1]
    longest_days = dict(horizons)[longest] / 7200

    price = sim.price()
    locked = tao_locked(sim)
    held = sim.staked + sim.protocol                    # alpha held, protocol alpha included
    shares = sim._shares()
    tao_block = float(block_emission(sim.total_issuance))
    root_prop = sim.root_proportion()
    alpha_emission = block_emission(sim.alpha_issuance())

    subnets = {}
    for i, netuid in enumerate(sim.netuids):
        s = snap.subnets[int(netuid)]
        p, x, y, w2 = price[i], sim.x[i], sim.y[i], sim.w2[i]
        r = (1 - w2) / w2                               # balancer w1/w2
        h, staked = held[i], sim.staked[i]
        rec = {
            'sn': int(netuid),
            'registered_at': s['registered_at'],
            'price': p,
            'moving_price': sim.moving_price[i],
            'tao_in': y,
            'alpha_in': x,
            'alpha_out': sim.alpha_out[i],
            'alpha_held': h,
            'alpha_protocol': sim.protocol[i],
            'alpha_burned': sim.alpha_out[i] - h,        # SubnetAlphaOut minus holdings, as before
            'tao_locked': locked[i],
            'root_prop': root_prop[i],
            'miner_burn': sim.miner_burned[i] * 100,
            # Today's JSON: share of the subnet's alpha emission burned by the owner-withheld
            # miner incentive (a fraction, not %).
            'burnpct': sim.miner_burned[i] * sim.w_miner[i],
            'emission_share': shares[i],
            'tao_emission': tao_block * shares[i],
            'alpha_emission': alpha_emission[i] if sim.eligible[i] else 0.0,
            'balancer_weight': w2,
            'tempo': int(sim.tempo[i]),
        }
        if x > 0 and p > 0:
            # Price after every staker sold (protocol alpha does not sell).
            rec['low_price'] = r * locked[i] / (x + staked)
            rec['low_price/price%'] = rec['low_price'] / p * 100
        if x > 0 and h > 0 and p > 0:
            rec['liq_price'] = y / h
            # Equilibrium: trade until the pool price equals the liquidation price
            # (with equal weights: until alpha in the pool equals alpha held).
            dx = (r * h - x) / (r + 1)
            x_eq = x + dx
            y_eq = y * (x / x_eq) ** r
            rec['eq_price'] = r * y_eq / x_eq
            rec['liq_price/price%'] = rec['liq_price'] / p * 100
            rec['alpha_in/alpha_held'] = rec['alpha_ratio'] = x / h
            rec['alpha_burned%'] = rec['alpha_burned'] / rec['alpha_out'] * 100 if rec['alpha_out'] else None
            rec['tao_dereg_excess'] = dereg_excess(snap, s, y, x, h, staked, p)
        for label in labels:
            growth = base.growth[label][i] - 1
            rec[f'yield_per_{label}%'] = _pct(growth)
            rec[f'price_drop_{DROP_NAMES.get(label, label)}%'] = _pct(1 - base.price[label][i] / p) if p else None
            rec[f'price_{label}'] = base.price[label][i]
        rec['yield_per_year%'] = _pct((base.growth[longest][i] - 1) * 365 / longest_days)
        net = base.growth[longest][i] * base.price[longest][i] / p - 1 if p else None
        est = selling.growth[longest][i] * selling.price[longest][i] / p - 1 if p else None
        rec[f'net_yield_per_{longest}%'] = _pct(net)
        rec[f'est_yield_per_{longest}%'] = _pct(est)
        rec['yield_4wpct'] = rec[f'est_yield_per_{longest}%']       # today's JSON name
        subnets[int(netuid)] = {k: _clean(v) for k, v in rec.items()}

    first = labels[0]
    first_blocks = dict(horizons)[first]
    burned_tao = float(np.nansum((base.burned[first] - sim.burned) * price)) / first_blocks
    result = {
        'block': snap.block,
        'time': snap.time,
        'spec_version': snap.spec_version,
        'emission': tao_block,
        'root_selling': _clean(float(base.root_tao[first]) / first_blocks),
        'alpha_burn': burned_tao,
        'locked_increase': float(np.nansum(base.tao_locked[first] - locked)) / first_blocks,
        'networkImmunityPeriod': snap.globals['immunity_period'],
        'taoInRefundDeploymentBlock': snap.globals['tao_in_refund_block'],
        'assumptions': {'root_claim': root_claim, 'root_take': round(snap.root_take, 6),
                        'miners_sell_in_est_yield': True,
                        'step_blocks': [[until, step] for until, step in schedule],
                        'horizons': {label: blocks for label, blocks in horizons}},
        'subnets': subnets,
    }
    log.debug('computed block %d: %d subnets, 2 projections of %d blocks in %.2fs',
             snap.block, len(subnets), max(b for _, b in horizons), time.monotonic() - t0)
    return result


def dereg_excess(snap, s, y, x, held, staked, price):
    """TAO stakers would receive if the subnet were dissolved now, beyond the spot value
    of their alpha (0 when the market pays more). On dissolution the pool's TAO is paid
    pro rata to alpha holders, protocol alpha included; for subnets registered after
    TaoInRefundDeploymentBlock the pool's own alpha takes a share too
    (staking/remove_stake.rs)."""
    denominator = held + (x if s['registered_at'] > snap.globals['tao_in_refund_block'] else 0)
    payout = y * staked / denominator if denominator else 0.0
    return max(0.0, payout - staked * price)


def _clean(v):
    if isinstance(v, (np.floating, float)):
        return float(v) if np.isfinite(v) else None
    if isinstance(v, np.integer):
        return int(v)
    return v
