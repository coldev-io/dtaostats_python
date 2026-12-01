"""Backtest the simulation's chain-driven flows against what the chain actually did.

    python -m dtaostats --block A --save-snapshot a.json.gz
    python -m dtaostats --block B --save-snapshot b.json.gz      # e.g. B = A + 7200
    python scripts/backtest.py a.json.gz b.json.gz

Simulates from A for (B - A) blocks with no trading and compares the alpha the
chain bought back (growth of SubnetProtocolAlpha) per subnet. Users trade in
between, so prices and therefore buys drift; the totals still have to agree.
"""
import asyncio
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dtaostats import model, simulate  # noqa: E402
from dtaostats.chain import BLOCKS_PER_DAY  # noqa: E402
from dtaostats.storage import SnapshotSource, fetch_state, load_snapshot  # noqa: E402


def load(path):
    meta, raw = load_snapshot(path)
    st = asyncio.run(fetch_state(SnapshotSource(raw), meta["block"], meta["hash"], meta["spec"]))
    return model.build(st)


def main(path_a, path_b, step=20):
    a, b = load(path_a), load(path_b)
    blocks = b.block - a.block
    if blocks <= 0 or blocks % BLOCKS_PER_DAY:
        sys.exit("B - A must be a positive whole number of days (multiple of 7200 blocks)")
    res, = simulate.run(a, (simulate.Scenario(),), days=blocks // BLOCKS_PER_DAY, step=step)
    common = [n for n in a.netuid if n in set(b.netuid)
              and a.registered_at[a.index(n)] == b.registered_at[b.index(n)]]
    ia, ib = [a.index(n) for n in common], [b.index(n) for n in common]
    actual = b.protocol[ib] - a.protocol[ia]
    sim = res.alpha_bought[ia]
    print(f"blocks {a.block} -> {b.block} ({blocks} blocks), {len(common)} subnets")
    print(f"alpha bought by the chain: actual {actual.sum():.1f}, simulated {sim.sum():.1f} "
          f"({100 * (sim.sum() / actual.sum() - 1):+.2f}%)")
    m = actual > 1
    if m.any():
        rel = 100 * (sim[m] / actual[m] - 1)
        print(f"per subnet ({m.sum()} with buys): median {np.median(rel):+.2f}%, "
              f"p10 {np.percentile(rel, 10):+.2f}%, p90 {np.percentile(rel, 90):+.2f}%")
    for n, x, y in sorted(zip(common, actual, sim), key=lambda t: -abs(t[2] - t[1]))[:5]:
        print(f"  sn{n}: actual {x:.1f} simulated {y:.1f}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2], *(int(v) for v in sys.argv[3:4]))
