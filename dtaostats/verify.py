"""Check the model against the chain: predict block N+1 from block N.

The coinbase runs in ``on_initialize``, before any extrinsic of the block, so
everything it writes in block N+1 is a pure function of the state after
block N. The runtime stores per-block views of what it did (TAO and alpha
injected, chain buy TAO, alpha emitted, the new moving price, the gate bar),
which makes an exact comparison possible.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from . import chain
from .rpc import Rpc
from .simulate import Simulator

log = logging.getLogger(__name__)


@dataclass
class Check:
    name: str
    compared: int
    max_abs: float
    max_rel: float
    worst: int | None
    unit: str

    def line(self) -> str:
        worst = f"  worst sn{self.worst}" if self.worst is not None and self.max_abs > 0 else ""
        return f"{self.name:<18} {self.compared:4d} subnets  max error {self.max_abs:6.0f} {self.unit}{worst}"


def _compare(name: str, unit: str, netuids, predicted, actual, scale: float) -> Check:
    """Errors in the chain's own integer units: rao for amounts (``scale`` 1e9,
    predictions floored like the runtime's u64 conversions), 2^-32 steps for
    the I96F32 moving price."""
    predicted = np.floor(np.asarray(predicted, dtype=float) * scale + 1e-6)
    actual = np.round(np.asarray(actual, dtype=float) * scale)
    err = np.abs(predicted - actual)
    worst = int(np.argmax(err)) if err.size else None
    return Check(name, int(err.size), float(err.max(initial=0.0)), 0.0,
                 int(netuids[worst]) if worst is not None else None, unit)


def one_block(rpc: Rpc, block: int) -> list[Check]:
    before = chain.load(rpc, block)
    after = chain.load(rpc, block + 1)
    sim = Simulator(before)
    _, first = sim.run(horizon=1, step=1)
    ids = [n for n in sim.netuids if n in after.subnets]
    idx = [sim.index[n] for n in ids]
    a = [after.subnets[n] for n in ids]
    rao, grid = 1e9, 2.0**32
    pairs = [  # (name, unit, predicted, chain value, scale)
        ("TAO injected", "rao", first.tao_active, "tao_in_emission", rao),
        ("alpha injected", "rao", first.alpha_active, "alpha_in_emission", rao),
        ("chain buy TAO", "rao", first.excess_tao, "excess_tao", rao),
        ("alpha emitted", "rao", first.alpha_emission, "alpha_out_emission", rao),
        ("moving price", "ulp", first.moving_price, "moving_price", grid),
    ]
    checks = [_compare(name, unit, ids, predicted[idx], [getattr(s, field) for s in a], scale)
              for name, unit, predicted, field, scale in pairs]
    bar_err = abs(first.gate_bar - after.gate_bar) / max(after.gate_bar, 1e-30)
    checks.append(Check("emission gate bar", 1, bar_err, bar_err, None, "(relative)"))
    log.info("verify %d -> %d: %s", block, block + 1, rpc.stats.summary())
    return checks
