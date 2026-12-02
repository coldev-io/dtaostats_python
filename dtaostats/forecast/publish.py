"""Which forecast run a block file shows, and how: pure functions of the runs and the block.

A run (Run) is one forecast from its base block: each scenario's cells at each horizon it has reached. A block file
shows one run or none (view):
- the newest finished run while its age (the file's block less the run's base block) is at most STALE_BLOCKS: every
  row and every horizon from that one run; a new run replaces it only once the new run has finished;
- else, the run in progress, once every scenario has reached its first horizon (a cold start): each horizon every
  scenario has reached, the others null, and meta.model_pending lists "sim";
- else none: no row has a forecast group, and meta.model_pending lists "sim".
"""

from dataclasses import dataclass, field

from ..chain.forecast import SCENARIOS
from . import legacy

STALE_BLOCKS = 21_600  # three days of 12-second blocks: an older run is not shown
DEFAULT_HORIZONS = (7200, 50400, 201600)  # the HORIZONS default (config.DEFAULTS)
STATE_VERSION = 1


@dataclass
class Run:
    """One forecast run. cells: {scenario: {horizon: {netuid: cells}}}; root_sell: {horizon: root's mean sale, TAO
    per block}; yield_4w: {netuid: the forecast's observed 4-week yield at the base block}; registered: {netuid:
    NetworkRegisteredAt at the base block}; labels: the forecast's own labels (meta.sim_labels); seconds: from the
    start to the newest horizon every scenario has reached, or to the finish."""

    block: int
    horizons: tuple
    registered: dict
    cells: dict = field(default_factory=dict)
    root_sell: dict = field(default_factory=dict)
    yield_4w: dict = field(default_factory=dict)
    labels: dict | None = None
    seconds: float = 0.0
    finished: bool = False

    def reached(self):
        """The horizons every scenario has reached, ascending."""
        return [h for h in self.horizons if all(h in self.cells.get(s, {}) for s in SCENARIOS)]

    def to_json(self):
        return {
            "version": STATE_VERSION, "block": self.block, "horizons": list(self.horizons),
            "registered": {str(n): at for n, at in self.registered.items()},
            "cells": {s: {str(h): {str(n): c for n, c in rows.items()} for h, rows in by_h.items()}
                      for s, by_h in self.cells.items()},
            "root_sell": {str(h): v for h, v in self.root_sell.items()},
            "yield_4w": {str(n): v for n, v in self.yield_4w.items()},
            "labels": self.labels, "seconds": self.seconds, "finished": self.finished,
        }

    @classmethod
    def from_json(cls, data):
        if data["version"] != STATE_VERSION:
            raise ValueError(f"state version {data['version']!r}, this program reads {STATE_VERSION}")
        return cls(
            block=int(data["block"]), horizons=tuple(int(h) for h in data["horizons"]),
            registered={int(n): at for n, at in data["registered"].items()},
            cells={s: {int(h): {int(n): c for n, c in rows.items()} for h, rows in by_h.items()}
                   for s, by_h in data["cells"].items()},
            root_sell={int(h): v for h, v in data["root_sell"].items()},
            yield_4w={int(n): v for n, v in data["yield_4w"].items()},
            labels=data["labels"], seconds=float(data["seconds"]), finished=bool(data["finished"]),
        )


def labels(result):
    """meta.sim_labels from one forecast result: the forecast's own labels, gathered over the rows. uncaptured: the
    inputs the run went without (each row's list, joined); gamma: how the opening gamma arrears were found;
    undefined: the rows whose yield or price base is not positive, with the reason."""
    rows = result["labels"]
    return {
        "first_flush": result["first_flush"],
        "uncaptured": sorted({name for label in rows.values() for name in label["uncaptured"]}),
        "gamma": sorted({label["evidence"] for label in rows.values()}),
        "undefined": {str(n): list(label["undefined"]) for n, label in sorted(rows.items()) if label["undefined"]},
        "assumptions": list(result["assumptions"]),
    }


def kept(result, scenario, horizons):
    """What a child sends back of one finished forecast: its cells, root's mean sales, the observed 4-week yields
    (the none scenario's) and its labels. The rows' observed group is not published: the block files carry their
    own, read at their block."""
    rows = result["rows"]
    return {
        "cells": {h: {n: row["sim"][scenario][str(h)] for n, row in rows.items()} for h in horizons},
        "root_sell": {int(h): v["root_sell_tao_per_block"] for h, v in result.get("checkpoint_totals", {}).items()},
        "yield_4w": {n: row["observed"].get("yield_per_4week") for n, row in rows.items()},
        "labels": labels(result),
    }


def record_horizon(run, scenario, horizon, cells, root_sell):
    """A child reached `horizon` in `scenario`."""
    run.cells.setdefault(scenario, {})[horizon] = cells
    if scenario == "root":
        run.root_sell[horizon] = root_sell


def record_result(run, scenario, result):
    """A child finished `scenario`; result = kept(...). Its cells replace the ones recorded on the way."""
    run.cells[scenario] = result["cells"]
    if scenario == "root":
        run.root_sell.update(result["root_sell"])
    if scenario == "none":
        run.yield_4w = result["yield_4w"]
    if run.labels is None:
        run.labels = result["labels"]


def fresh(run, block):
    """True when a block file at `block` may show `run`: its base block is not after `block`, and its age is at most
    STALE_BLOCKS."""
    return 0 <= block - run.block <= STALE_BLOCKS


def view(finished, current, block, horizons):
    """What a block file at `block` shows: the finished run, the run in progress (cold start) or none."""
    horizons = tuple(horizons)
    if finished is not None and finished.horizons == horizons and fresh(finished, block):
        return View(block, horizons, finished, horizons)
    if current is not None and current.horizons == horizons and fresh(current, block) and current.reached():
        return View(block, horizons, current, tuple(current.reached()))
    return View(block, horizons)


@dataclass(frozen=True)
class View:
    """The forecast a block file shows: `run` (None: none) at the horizons `shown`."""

    block: int
    horizons: tuple = DEFAULT_HORIZONS
    run: Run | None = None
    shown: tuple = ()

    @property
    def age(self):
        """meta.sim_age_blocks: the file's block less the run's base block; None with no run."""
        return None if self.run is None else self.block - self.run.block

    @property
    def complete(self):
        """Every configured horizon shown: meta.model_pending does not list "sim"."""
        return self.run is not None and self.shown == self.horizons

    def _same(self, netuid, registered):
        return self.run.registered.get(netuid) == registered

    def sim(self, netuid, registered):
        """The row's forecast group {scenario: {horizon: cells or None}}, or None with no run. A horizon not shown,
        and every horizon of a netuid the run does not have (registered after its base block, or registered again
        since), is None."""
        if self.run is None:
            return None
        same = self._same(netuid, registered)
        return {s: {str(h): self.run.cells[s][h].get(netuid) if same and h in self.shown else None
                    for h in self.horizons} for s in SCENARIOS}

    def legacy(self, netuid, registered, choices):
        """legacy.cells for the row: today's forecast keys and columns."""
        yield_4w = self.run.yield_4w.get(netuid) if self.run and self._same(netuid, registered) else None
        return legacy.cells(self.sim(netuid, registered), yield_4w, choices)

    def root_sell(self):
        """totals.root_sell_tao_per_block: root's mean sale over the run's first 7200 blocks, TAO per block; None
        while 7200 is not shown (or not configured)."""
        return self.run.root_sell.get(7200) if self.run is not None and 7200 in self.shown else None

    def meta(self):
        """The forecast's meta keys, in their order."""
        return {
            "sim_s": round(self.run.seconds, 3) if self.run else 0.0,
            "horizons": list(self.horizons),
            "sim_block": None if self.run is None else self.run.block,
            "sim_age_blocks": self.age,
            "sim_labels": None if self.run is None else self.run.labels,
        }
