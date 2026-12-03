"""Turn a document into files: the latest JSON and CSV, and one JSON per block.

Files are written under a temporary name and renamed, so a reader never
sees half a file.
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

LATEST_JSON = "dtaostats.json"
LATEST_CSV = "dtaostats.csv"
BLOCKS_DIR = "blocks"

DAY, WEEK, FOUR_WEEKS = 7_200, 50_400, 201_600
BLOCKS_PER_YEAR = 365.25 * DAY


def to_json(document: dict) -> str:
    """One line per top-level key: still plain JSON, and `grep '"sn64"'` finds a subnet."""
    lines = [f"{json.dumps(key)}: {json.dumps(_finite(value), separators=(',', ':'))}" for key, value in document.items()]
    return "{\n" + ",\n".join(lines) + "\n}\n"


def to_csv(document: dict) -> str:
    """One row per subnet. Columns the previous CSV had keep their names."""
    meta = document["meta"]
    columns = _columns(meta["horizons"], list(meta["scenarios"]))
    rows = [",".join(name for name, _ in columns)]
    for key, subnet in document.items():
        if key.startswith("sn"):
            rows.append(",".join(_cell(value(key[2:], subnet)) for _, value in columns))
    return "\n".join(rows) + "\n"


class Writer:
    """Writes documents into `out_dir` and keeps the `keep_blocks` per-block files written last."""

    def __init__(self, out_dir: str, keep_blocks: int):
        self.out_dir = Path(out_dir)
        self.keep_blocks = keep_blocks
        self.latest = -math.inf  # `order` of the document in the latest files
        self._folder().mkdir(parents=True, exist_ok=True)

    def write(self, block: int, json_text: str, csv_text: str | None = None, order: float | None = None) -> bool:
        """Store one block's document. Returns whether it became the latest.

        Blocks can finish out of order when several are computed at once;
        an older one never replaces a newer latest file. `order` tells
        which is older: the caller's count or clock, since a block number
        goes back when the node's best chain changes. Without one, the
        block number has to do.
        """
        self._folder().mkdir(parents=True, exist_ok=True)  # it may have been emptied since the start
        if self.keep_blocks:
            _replace(self.out_dir / BLOCKS_DIR / f"{block}.json", json_text)
            self._prune()
        order = block if order is None else order
        if order < self.latest:
            return False
        self.latest = order
        _replace(self.out_dir / LATEST_JSON, json_text)
        if csv_text is not None:
            _replace(self.out_dir / LATEST_CSV, csv_text)
        return True

    def _folder(self) -> Path:
        return self.out_dir / BLOCKS_DIR if self.keep_blocks else self.out_dir

    def _prune(self) -> None:
        files = [path for path in (self.out_dir / BLOCKS_DIR).iterdir() if re.fullmatch(r"\d+\.json", path.name)]
        files.sort(key=lambda path: (path.stat().st_mtime_ns, int(path.stem)))  # by when they were written
        for path in files[: -self.keep_blocks]:
            path.unlink(missing_ok=True)


def _replace(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)  # half a file, on a full disk
        raise


def _finite(value):
    """JSON has no NaN or infinity: such a number becomes null."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def _cell(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return float.__repr__(value) if isinstance(value, float) else str(value)


def _percent(part: float, whole: float) -> float | None:
    return round(100.0 * part / whole, 4) if whole else None


def _columns(horizons: dict[str, int], scenarios: list[str]) -> list[tuple[str, object]]:
    """(name, function of (netuid text, subnet)) for every CSV column, in order."""

    def field(name):
        return lambda _, subnet: subnet[name]

    def projected(label, scenario, name, sign=1.0, scale=1.0):
        return lambda _, subnet: round(sign * scale * subnet["proj"][label][scenario][name], 4)

    columns = [
        ("sn", lambda netuid, _: netuid),
        ("registered_at", field("registered_at")),
        ("price", field("price")),
        ("low_price", field("low_price")),
        ("low_price/price%", lambda _, s: _percent(s["low_price"], s["price"])),
        ("eq_price", field("eq_price")),
        ("tao_in", field("tao_in")),
        ("alpha_in", field("alpha_in")),
        ("alpha_out", field("alpha_out")),
        ("alpha_held", field("alpha_held")),
        ("alpha_protocol", field("alpha_protocol")),
        ("alpha_burned", field("alpha_burned")),
        ("alpha_in/alpha_held", field("alpha_ratio")),
        ("alpha_burned%", lambda _, s: _percent(s["alpha_burned"], s["alpha_out"])),
        ("tao_locked", field("tao_locked")),
        ("tao_dereg_excess", field("tao_dereg_excess")),
        ("liq_price", field("liq_price")),
        ("liq_price/price%", lambda _, s: _percent(s["liq_price"], s["price"])),
        ("root_prop", field("root_prop")),
    ]
    # The previous CSV's projection columns: what the chain does by itself (the
    # first scenario), then the estimate with miners selling.
    label = {blocks: name for name, blocks in horizons.items()}
    base = scenarios[0] if scenarios else None
    if base and DAY in label:
        columns.append(("yield_per_day%", projected(label[DAY], base, "yield_pct")))
    if base and WEEK in label:
        columns.append(("yield_per_week%", projected(label[WEEK], base, "yield_pct")))
    if base and FOUR_WEEKS in label:
        four = label[FOUR_WEEKS]
        columns.append(("yield_per_4week%", projected(four, base, "yield_pct")))
        columns.append(("yield_per_year%", projected(four, base, "yield_pct", scale=BLOCKS_PER_YEAR / FOUR_WEEKS)))
    for blocks, name in ((DAY, "one_day"), (WEEK, "one_week"), (FOUR_WEEKS, "four_weeks")):
        if base and blocks in label:
            columns.append((f"price_drop_{name}%", projected(label[blocks], base, "price_chg_pct", sign=-1.0)))
    if base and FOUR_WEEKS in label:
        columns.append(("net_yield_per_4week%", projected(label[FOUR_WEEKS], base, "net_yield_pct")))
    columns.append(("miner_burn", lambda _, s: round(100.0 * s["miner_burned"], 4)))
    columns.append(("est_yield_per_4week%", lambda _, s: None if s["yield_4wpct"] is None else round(s["yield_4wpct"], 4)))
    columns.append(("w2", field("quote_weight")))
    # New columns.
    for name in ("trading_price", "moving_price", "emission_share", "tao_emission", "chain_buy", "burnpct"):
        columns.append((name, field(name)))
    for name in ("epoch_in", "immune_blocks", "prune_rank", "unfavorable_dereg"):
        columns.append((name, field(name)))
    for horizon in horizons:
        for scenario in scenarios:
            columns.append((f"price_{horizon}_{scenario}", lambda _, s, h=horizon, c=scenario: s["proj"][h][c]["price"]))
            columns.append((f"yield_{horizon}_{scenario}%", projected(horizon, scenario, "yield_pct")))
            columns.append((f"net_yield_{horizon}_{scenario}%", projected(horizon, scenario, "net_yield_pct")))
    return columns
