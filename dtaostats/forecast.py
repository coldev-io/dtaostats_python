"""The no-trading forecast: the chain's block step, run forward from one snapshot.

Two scenarios, the two ends of the owner's spectrum (see README, "Actors"):
  main         nobody trades; root stakers claim and sell their root dividends as they are
               paid; the TAO/USD oracle keeps feeding; validators keep their weights
  miners_sell  the same, and miners also sell every epoch's incentive

The first block is stepped exactly (k = 1, the step `verify` checks against the chain);
after that, steps of k blocks (DTAOSTATS_STEP, default automatic). Every horizon is
reached exactly, so its figures belong to the same block in every scenario.
"""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
import logging
import multiprocessing
import os
import time

from .chain.state import State
from .chain.step import Actors, block_step

SCENARIOS = {
    "main": Actors(root_sell=True, miners_sell=False, oracle=True),
    "miners_sell": Actors(root_sell=True, miners_sell=True, oracle=True),
}

AUTO_STEP = 100          # blocks per step after the first day (measured: see README)
AUTO_STEP_FIRST_DAY = 20


@dataclass
class Forecast:
    start: State                                   # the state at the snapshot block
    horizons: list                                 # [(label, blocks)]
    at: dict = field(default_factory=dict)         # scenario -> label -> State at that horizon
    step: int = 0
    ms: dict = field(default_factory=dict)         # scenario -> milliseconds


def _steps(total, marks, step):
    """Step sizes from 0 to `total`: 1 first, then `step` (or the automatic schedule),
    never stepping over a mark."""
    b, out = 0, []
    marks = sorted(set(marks) | {total})
    while b < total:
        if b == 0:
            k = 1
        elif step:
            k = step
        else:
            k = AUTO_STEP_FIRST_DAY if b < 7200 else AUTO_STEP
        nxt = next(m for m in marks if m > b)
        k = min(k, nxt - b)
        out.append(k)
        b += k
    return out


def run(st, horizons, actors, step=0):
    """Advance `st` (in place) to every horizon; returns {label: State copy}."""
    start = st.block
    marks = {blocks: label for label, blocks in horizons}
    out = {}
    b = 0
    for k in _steps(max(marks), list(marks), step):
        b += k
        block_step(st, start + b, actors, k)
        if b in marks:
            out[marks[b]] = st.copy()
    return out


_pool = None


def _workers():
    """Scenarios run in parallel processes when the machine has more than one core."""
    global _pool
    if _pool is None and (os.cpu_count() or 1) > 1:
        try:
            _pool = ProcessPoolExecutor(max_workers=len(SCENARIOS),
                                        mp_context=multiprocessing.get_context("fork"))
        except (OSError, ValueError) as e:
            logging.getLogger("dtaostats").warning("running scenarios one by one: %s", e)
            _pool = False
    return _pool or None


def _timed_run(st, horizons, actors, step):
    t = time.monotonic()
    out = run(st, horizons, actors, step)
    return out, (time.monotonic() - t) * 1000


def forecast(snap, horizons, step=0):
    fc = Forecast(start=State(snap), horizons=horizons, step=step)
    pool = _workers()
    if pool:
        jobs = {name: pool.submit(_timed_run, fc.start, horizons, actors, step)
                for name, actors in SCENARIOS.items()}
        results = {name: job.result() for name, job in jobs.items()}
    else:
        results = {name: _timed_run(fc.start.copy(), horizons, actors, step)
                   for name, actors in SCENARIOS.items()}
    for name, (at, ms) in results.items():
        fc.at[name], fc.ms[name] = at, ms
    return fc
