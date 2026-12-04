"""Which forecast run a block file shows, and how: pure functions of the runs and the block.

A run (Run) is one forecast from its base block: each scenario's cells at each horizon. The default path runs two
scenarios and publishes them under their own names (OUTPUTS): miners_hold = the chain forecast's "root" (root sells
the alpha it is paid, the miners hold theirs), miners_sell = its "root_miner" (the miners sell their pay too). The
chain's third scenario, "none", is not on the default path (it stays callable: dtaostats.chain.forecast).

A block file shows one run or none (view): the newest finished run, made with the file's HORIZONS and FORECAST_STEP,
while its age (the file's block less the run's base block) is at most STALE_BLOCKS: every row and every horizon from
that one run; a new run replaces it only once the new run has finished. A run in progress is never shown: the loop
writes no file before its first run has finished (runner.Forecast.complete), so every file it writes is whole.
"""

import hashlib
from dataclasses import dataclass, field

from . import legacy

STALE_BLOCKS = 21_600  # three days of 12-second blocks: an older run is not shown
DEFAULT_HORIZONS = (7200, 50400, 201600)  # the HORIZONS default (config.DEFAULTS)
STATE_VERSION = 2  # 2: the step and the two default-path scenarios; a version 1 state is not read
OUTPUTS = (("miners_hold", "root"), ("miners_sell", "root_miner"))  # (published name, the chain's scenario)
SCENARIOS = tuple(scenario for _, scenario in OUTPUTS)  # the scenarios a default run computes, in this order
CELLS = ("price_drop_pct", "alpha_yield_pct")  # each output's cells at each horizon (the engine's _metrics)
LAST_CELL = {"miners_hold": "net_yield_pct", "miners_sell": "est_yield_pct"}  # one more cell at the longest horizon
RUN_TAG = hashlib.sha256(",".join(name for name, _ in OUTPUTS).encode()).hexdigest()[:12]


def run_id(base_block, step_k):
    """meta.forecast.run_id: the base block, the step and the first 12 hex digits of sha256("miners_hold,
    miners_sell")."""
    return f"{base_block}-{step_k}-{RUN_TAG}"


def cell_names(name, horizon, horizons):
    """The cells of output `name` at `horizon`, in their order."""
    return CELLS + ((LAST_CELL[name],) if horizon == max(horizons) else ())


def columns(horizons):
    """The CSV's forecast columns, each named by its JSON path: output x horizon ascending x CELLS, then each
    output's cell at the longest horizon."""
    horizons = sorted(horizons)
    return ([f"sim.{name}.{h}.{cell}" for name, _ in OUTPUTS for h in horizons for cell in CELLS]
            + [f"sim.{name}.{horizons[-1]}.{LAST_CELL[name]}" for name, _ in OUTPUTS])


@dataclass
class Run:
    """One forecast run. cells: {scenario: {horizon: {netuid: cells}}}; root_sell: {horizon: root's mean sale, TAO
    per block}; yield_4w: {netuid: the forecast's observed 4-week yield at the base block}; registered: {netuid:
    NetworkRegisteredAt at the base block}; labels: the forecast's own labels (meta.sim_labels); seconds: from the
    start to the finish; step_k: the blocks per forecast step it ran with (FORECAST_STEP)."""

    block: int
    horizons: tuple
    registered: dict
    cells: dict = field(default_factory=dict)
    root_sell: dict = field(default_factory=dict)
    yield_4w: dict = field(default_factory=dict)
    labels: dict | None = None
    seconds: float = 0.0
    finished: bool = False
    step_k: int = 1

    def reached(self):
        """The horizons every default-path scenario has reached, ascending."""
        return [h for h in self.horizons if all(h in self.cells.get(s, {}) for s in SCENARIOS)]

    def to_json(self):
        return {
            "version": STATE_VERSION, "block": self.block, "horizons": list(self.horizons), "step_k": self.step_k,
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
            block=int(data["block"]), horizons=tuple(int(h) for h in data["horizons"]), step_k=int(data["step_k"]),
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
    and its labels. The rows' observed group is not published: the block files carry their own, read at their
    block."""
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
    """A child finished `scenario`; result = kept(...). Its cells replace the ones recorded on the way. The observed
    4-week yields and the labels do not depend on the scenario: the first result gives them."""
    run.cells[scenario] = result["cells"]
    if scenario == "root":
        run.root_sell.update(result["root_sell"])
    if not run.yield_4w:
        run.yield_4w = result["yield_4w"]
    if run.labels is None:
        run.labels = result["labels"]


def fresh(run, block):
    """True when a block file at `block` may show `run`: its base block is not after `block`, and its age is at most
    STALE_BLOCKS."""
    return 0 <= block - run.block <= STALE_BLOCKS


def fits(run, horizons, step_k):
    """True when `run` has finished and was made with these HORIZONS and this FORECAST_STEP."""
    return run.finished and run.horizons == tuple(horizons) and run.step_k == step_k


def view(finished, block, horizons, step_k=1):
    """What a block file at `block` shows: the newest finished run when it fits the settings and is fresh, else
    none."""
    horizons = tuple(horizons)
    if finished is not None and fits(finished, horizons, step_k) and fresh(finished, block):
        return View(block, horizons, finished, step_k)
    return View(block, horizons, None, step_k)


@dataclass(frozen=True)
class View:
    """The forecast a block file shows: `run` (None: none), with the settings' horizons and step."""

    block: int
    horizons: tuple = DEFAULT_HORIZONS
    run: Run | None = None
    step_k: int = 1

    @property
    def age(self):
        """meta.sim_age_blocks: the file's block less the run's base block; None with no run."""
        return None if self.run is None else self.block - self.run.block

    @property
    def complete(self):
        """A run is shown, whole: meta.model_pending does not list "sim"."""
        return self.run is not None

    @property
    def run_id(self):
        """The shown run's id (run_id), or None."""
        return None if self.run is None else run_id(self.run.block, self.run.step_k)

    def _same(self, netuid, registered):
        return self.run.registered.get(netuid) == registered

    def sim(self, netuid, registered):
        """The row's forecast group {output: {horizon: {cell: value}}} (OUTPUTS, CELLS, LAST_CELL), or None with no
        run. Each value is the engine's own cell (null where the engine leaves it undefined); every value of a netuid
        the run does not have (registered after its base block, or registered again since) is null, and
        undefined() names why."""
        if self.run is None:
            return None
        same = self._same(netuid, registered)
        group = {}
        for name, scenario in OUTPUTS:
            group[name] = {}
            for h in self.horizons:
                found = (self.run.cells.get(scenario, {}).get(h, {}).get(netuid) if same else None) or {}
                group[name][str(h)] = {cell: found.get(cell) for cell in cell_names(name, h, self.horizons)}
        return group

    def undefined(self, netuid, registered):
        """The row's sim_undefined: why some of its forecast cells are null ([] when none is), or None with no run."""
        if self.run is None:
            return None
        if not self._same(netuid, registered):
            return [f"not in the forecast run from block {self.run.block}: registered after it, or again since"]
        if any(netuid not in self.run.cells.get(s, {}).get(h, {}) for s in SCENARIOS for h in self.horizons):
            return [f"not in the forecast run from block {self.run.block}: not started at it"]
        return list((self.run.labels or {}).get("undefined", {}).get(str(netuid), []))

    def legacy(self, netuid, registered, choices):
        """legacy.cells for the row: today's forecast keys and columns."""
        return legacy.cells(self.sim(netuid, registered), choices)

    def root_sell(self):
        """totals.root_sell_tao_per_block: root's mean sale over the run's first 7200 blocks, TAO per block; None
        with no run, or when 7200 is not a configured horizon."""
        return self.run.root_sell.get(7200) if self.run is not None and 7200 in self.horizons else None

    def meta(self):
        """The forecast's meta keys, in their order."""
        return {
            "sim_s": round(self.run.seconds, 3) if self.run else 0.0,
            "horizons": list(self.horizons),
            "sim_block": None if self.run is None else self.run.block,
            "sim_age_blocks": self.age,
            "sim_labels": None if self.run is None else self.run.labels,
        }

    def forecast(self):
        """meta.forecast: the shown run's id, base block, step, mode, seconds, outputs and horizons; None with no
        run."""
        if self.run is None:
            return None
        return {
            "run_id": self.run_id,
            "base_block": self.run.block,
            "step_k": self.run.step_k,
            "mode": "fast" if self.run.step_k > 1 else "exact",
            "seconds": round(self.run.seconds, 3),
            "scenarios": [name for name, _ in OUTPUTS],
            "horizons": list(self.run.horizons),
        }
