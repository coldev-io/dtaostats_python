"""Check the simulation against the chain: simulate one block from the state at block
N and compare with what the runtime recorded at N+1. The coinbase runs at the start
of a block, before any transaction, so with the right model the two agree up to
rounding."""
import logging

import numpy as np

from .model import Sim, RAO

log = logging.getLogger(__name__)

# (model term, recorded storage item, tolerance in rao)
TERMS = (
    ('alpha_out', 'rec_alpha_out', 1),     # SubnetAlphaOutEmission
    ('tao_in', 'rec_tao_in', 2),           # SubnetTaoInEmission
    ('excess', 'rec_excess', 2),           # SubnetExcessTao (chain buys)
    ('alpha_in', 'rec_alpha_in', 100),     # SubnetAlphaInEmission (TAO / price in U64F64)
)
MOVING_PRICE_TOLERANCE = 1e-5              # relative


def verify(before, after) -> tuple[bool, list[str]]:
    """before, after: snapshots at consecutive blocks. Returns (ok, report lines)."""
    if after.block != before.block + 1:
        raise ValueError('snapshots must be consecutive blocks')
    sim = Sim(before)
    with np.errstate(all='ignore'):
        sim.step(1)
    ok, lines = True, [f'block {after.block}: simulated from {before.block}, {len(sim.netuids)} subnets']
    for term, item, tolerance in TERMS:
        ours = sim.last_terms[term] * RAO
        chain = np.array([after.subnets[int(n)][item] for n in sim.netuids], dtype=float)
        diff = np.abs(ours - chain)
        worst = int(np.argmax(diff))
        passed = diff[worst] <= tolerance
        ok &= passed
        lines.append(f'  {item:24s} max |diff| {diff[worst]:10.1f} rao (sn{sim.netuids[worst]}), '
                     f'total {chain.sum() / RAO:.6f}  {"ok" if passed else "MISMATCH"}')
    chain_mp = np.array([after.subnets[int(n)]['moving_price'] for n in sim.netuids])
    mask = chain_mp > 0
    rel = np.abs(sim.moving_price[mask] - chain_mp[mask]) / chain_mp[mask]
    passed = rel.max() <= MOVING_PRICE_TOLERANCE
    ok &= passed
    lines.append(f'  {"SubnetMovingPrice":24s} max rel diff {rel.max():.2e}  {"ok" if passed else "MISMATCH"}')
    return bool(ok), lines
