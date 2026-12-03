"""Measure the model against the chain.

Take the state at one block, simulate the next block, and compare with the
state the chain itself reached. Nothing here is a prediction: both ends
are read from the node. The service repeats this at every block.

- `COINBASE` items are written by the coinbase, which runs before any
  transaction of its block. They follow from the previous state alone, so
  the model has to reproduce them on every subnet, whatever is traded.
- `GAMMA`, the alpha of each gamma share that is not yet converted, is
  settled by the epochs, which also run before any transaction. It says
  whether the chain converted a share and how much alpha it sold.
- `POOL` items are also moved by trades, which no model can know in
  advance. They have to match on quiet subnets: those whose trading volume
  grew by the chain's own swaps and nothing else. Those are its buys with
  excess TAO and its gamma conversions, which the model computes.

`SubnetAlphaOut` is shown but not judged. The chain can recycle a queued
root dividend in any block, and an epoch withholds the part of miner
emission that went to the owner's hotkeys; only its per-account state
decides either.

A projection is this one-block step applied again and again, so a window
of blocks is checked block by block, each from the true state before it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .rpc import NodeClient, NodeUnavailable, RpcError
from .simulate import SCENARIOS, Simulation
from .snapshot import Snapshot, fetch

COINBASE = (
    "SubnetTaoInEmission",
    "SubnetAlphaInEmission",
    "SubnetAlphaOutEmission",
    "SubnetExcessTao",
    "SubnetMovingPrice",
    "PendingOwnerCut",
    "PendingServerEmission",
    "PendingValidatorEmission",
    "PendingRootAlphaDivs",
    "PendingGammaEmission",
    "LastEpochBlock",
)
GAMMA = "UnconvertedGammaEmission"
POOL = ("SubnetTAO", "SubnetAlphaIn", "SubnetProtocolAlpha", "SwapBalancer", "SubnetAlphaOut")
ITEMS = COINBASE + (GAMMA,) + POOL
NOT_JUDGED = ("SubnetAlphaOut",)

# The chain computes in fixed point and the model in float64, so the last
# digits can differ: rao for amounts, 2**-32 TAO for the moving price, 1e-18
# for the pool weight. A difference counts against the model only if it is
# beyond both limits.
ABSOLUTE_LIMIT = 4.0  # in the item's own unit
RELATIVE_LIMIT = 1e-9  # of the chain's value


@dataclass
class Row:
    """How one storage item compares over the subnets it was compared on."""

    item: str
    compared: int = 0
    exact: int = 0
    max_diff: float = 0.0
    max_relative: float = 0.0
    worst: tuple[int, int] | None = None  # (netuid, block) of the largest difference
    ok: bool = True

    @property
    def judged(self) -> bool:
        return self.item not in NOT_JUDGED

    def add(self, other: Row) -> None:
        self.compared += other.compared
        self.exact += other.exact
        self.max_relative = max(self.max_relative, other.max_relative)
        self.ok = self.ok and other.ok
        if other.max_diff > self.max_diff:
            self.max_diff, self.worst = other.max_diff, other.worst


@dataclass
class Check:
    """The outcome for blocks `first` to `last`, each simulated from the block before it."""

    first: int
    last: int
    spec_version: int
    subnets: int
    rows: list[Row]
    cut_short: str = ""  # why fewer blocks were compared than asked for, if so

    @property
    def ok(self) -> bool:
        return all(row.ok for row in self.rows)

    def summary(self) -> dict:
        """The short form that goes into each document's `meta.check`."""
        return {
            "block": self.last,
            "ok": self.ok,
            "subnets": self.subnets,
            # The largest difference in what the coinbase recorded, in rao.
            "max_diff": max((row.max_diff for row in self.rows if row.item in COINBASE), default=0.0),
            "failed": [row.item for row in self.rows if not row.ok],
        }

    def render(self) -> str:
        blocks = f"block {self.last}" if self.first == self.last else f"blocks {self.first} to {self.last}, each"
        lines = [
            f"{blocks} simulated from the block before, {self.subnets} subnets",
            f"  {'storage item':26s}{'compared':>9s}{'exact':>8s}{'max diff':>12s}{'relative':>10s}  where",
        ]
        for row in self.rows:
            where = f"sn{row.worst[0]} at {row.worst[1]}" if row.worst and row.max_diff else ""
            note = "  <-- over the limit" if not row.ok else "" if row.judged else "  (not judged)"
            lines.append(
                f"  {row.item:26s}{row.compared:9d}{row.exact:8d}{row.max_diff:12.6g}{row.max_relative:10.1e}  {where}{note}"
            )
        limit = f"{ABSOLUTE_LIMIT:g} units and {RELATIVE_LIMIT:.0e} of the value"
        lines.append(f"  {'OK' if self.ok else 'DIFFERENT'} (a difference counts if it is beyond both {limit})")
        if self.cut_short:
            lines.append(f"  INCOMPLETE: {self.cut_short}")
        return "\n".join(lines)


def compare(before: Snapshot, after: Snapshot) -> Check:
    """Simulate the block of `after` from the state of `before`, its parent, and compare item by item."""
    if after.block != before.block + 1:
        raise ValueError("the second snapshot must be of the block after the first")
    simulation = Simulation(before, (SCENARIOS["hold"],))
    simulation.advance(1)
    model = simulation.storage()
    own_volume = simulation.frame().volume[0]

    then = {netuid: i for i, netuid in enumerate(before.netuids)}
    now = {netuid: i for i, netuid in enumerate(after.netuids)}
    common = [(j, netuid) for j, netuid in enumerate(simulation.netuids) if netuid in now]
    volume_then, volume_now = before.column("SubnetVolume"), after.column("SubnetVolume")
    # The chain's own swaps count as volume, so a quiet subnet's volume grows by exactly those.
    quiet = [
        (j, netuid)
        for j, netuid in common
        if abs(volume_now[now[netuid]] - volume_then[then[netuid]] - own_volume[j]) <= ABSOLUTE_LIMIT
    ]

    shares = simulation.unconverted_gamma()
    pairs = [pair for pair in shares if pair in after.unconverted_gamma]

    rows = []
    for item in ITEMS:
        if item == GAMMA:
            netuids = [subnet for subnet, _ in pairs]
            mine = [shares[pair][0] for pair in pairs]
            theirs = [after.unconverted_gamma[pair] for pair in pairs]
        else:
            chosen = common if item in COINBASE else quiet
            netuids = [netuid for _, netuid in chosen]
            mine = [model[item][0, j] for j, _ in chosen]
            theirs = [after.column(item)[now[netuid]] or 0 for netuid in netuids]
        row = Row(item, compared=len(netuids))
        if netuids:
            theirs = np.array(theirs, dtype=float)
            diff = np.abs(np.array(mine) - theirs)
            relative = diff / np.maximum(np.abs(theirs), 1.0)
            at = int(diff.argmax())
            row.exact = int((diff < 0.5).sum())
            row.max_diff = float(diff[at])
            row.max_relative = float(relative.max())
            row.worst = (netuids[at], after.block)
            if row.judged:
                row.ok = not ((diff > ABSOLUTE_LIMIT) & (relative > RELATIVE_LIMIT)).any()
        rows.append(row)
    return Check(
        first=after.block,
        last=after.block,
        spec_version=after.values["LastRuntimeUpgrade"],
        subnets=len(common),
        rows=rows,
    )


def merge(checks: list[Check]) -> Check:
    """Checks of consecutive blocks as one: counts added up, the largest differences kept."""
    rows = [Row(item) for item in ITEMS]
    for check in checks:
        for total, row in zip(rows, check.rows):
            total.add(row)
    return Check(
        first=checks[0].first,
        last=checks[-1].last,
        spec_version=checks[-1].spec_version,
        subnets=max(check.subnets for check in checks),
        rows=rows,
    )


def run(client: NodeClient, blocks: int = 1, at: int | None = None) -> Check:
    """Check the `blocks` blocks ending at block `at` (default: the finalized head).

    A node that stops giving state on the way, because it has pruned the
    older blocks or rations them, cuts the window short, and so does
    Ctrl-C: the blocks compared until then are reported, and `cut_short`
    says why there are no more.
    """
    if blocks < 1:
        raise ValueError("at least one block is needed")
    later = fetch(client, client.head_hash(finalized=True) if at is None else client.block_hash(at))
    # Each snapshot names its parent, so the window is read backwards without asking for block hashes.
    steps = []
    cut_short = ""
    for _ in range(blocks):
        try:
            earlier = fetch(client, later.values["ParentHash"], later)
            steps.append(compare(earlier, later))
        except (NodeUnavailable, RpcError, KeyboardInterrupt) as error:
            if not steps:
                raise
            interrupted = isinstance(error, KeyboardInterrupt)
            why = "interrupted" if interrupted else f"no state from the node before block {later.block} ({error})"
            cut_short = f"{len(steps)} of {blocks} blocks; {why}"
            break
        later = earlier
    check = merge(steps[::-1])
    check.cut_short = cut_short
    return check
