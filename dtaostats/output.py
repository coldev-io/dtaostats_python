"""dtaostats.csv and dtaostats.json in the formats dtaostats.io publishes today."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .metrics import Row, Totals, drop_column
from .simulate import DEFAULT_HORIZON_DAYS

CSV_COLUMNS = [
    "sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in", "alpha_in",
    "alpha_out", "alpha_held", "alpha_protocol", "alpha_burned", "alpha_in/alpha_held", "alpha_burned%",
    "tao_locked", "tao_dereg_excess", "liq_price", "liq_price/price%", "root_prop", "yield_per_day%",
    "yield_per_week%", "yield_per_4week%", "yield_per_year%", "price_drop_one_day%",
    "price_drop_one_week%", "price_drop_four_weeks%", "net_yield_per_4week%", "miner_burn",
    "est_yield_per_4week%", "TH", "TH0f", "w2", "X1", "X2", "stakef", "phi", "adebt", "abought",
    "underwater", "F", "gain", "gain100", "gain300", "gain1000", "gain3000", "gain10000", "gain30000",
    "gain140000",
]
DROP_COLUMNS = ["price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%"]

# Columns the old script prints with exactly four decimals; the rest use Python's repr.
FOUR_DP = {
    "low_price/price%", "alpha_burned%", "liq_price/price%", "yield_per_day%", "yield_per_week%",
    "yield_per_4week%", "yield_per_year%", "price_drop_one_day%", "price_drop_one_week%",
    "price_drop_four_weeks%", "net_yield_per_4week%", "miner_burn", "est_yield_per_4week%",
}

# `burnpct` keeps the old scale, 0.41 × miner_burn / 100, so it always agrees with the CSV's
# `miner_burn` (the frontend turns one into the other by dividing by 0.41).
MINER_SHARE = 0.41


def csv_columns(horizon_days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> list[str]:
    """CSV_COLUMNS with one price-drop column per horizon where the default three stand."""
    at = CSV_COLUMNS.index(DROP_COLUMNS[0])
    rest = [c for c in CSV_COLUMNS if c not in DROP_COLUMNS]
    return rest[:at] + [drop_column(d) for d in horizon_days] + rest[at:]


def _cell(column: str, value) -> str:
    if value is None:
        return ""  # column kept, value not produced (see README, "Not done")
    if column in FOUR_DP or column.startswith("price_drop_"):
        return f"{value:.4f}"
    if isinstance(value, float) and value == 0:
        return "0"
    return str(value)


def to_csv(rows: list[Row], horizon_days: tuple[int, ...] = DEFAULT_HORIZON_DAYS) -> str:
    columns = csv_columns(horizon_days)
    lines = [",".join(columns)]
    for r in rows:
        lines.append(",".join(_cell(c, r.values.get(c)) for c in columns))
    return "\n".join(lines) + "\n"


def to_json(block: int, time: float, rows: list[Row], totals: Totals, block_time: float | None = None,
            settings: dict | None = None, horizons: dict | None = None) -> str:
    """`time` is when the file is written, as before; `block_time`, `settings`, `totals` and
    `horizons` (the block the price drops were worked out from, and the run's time) are new."""
    doc = {"time": time, "block": block}
    for r in rows:
        v = r.values
        doc[f"sn{v['sn']}"] = {
            "price": v["price"],
            "trading_price": r.s.pool_price,
            "low_price": v["low_price"],
            "tao_in": v["tao_in"],
            "alpha_in": v["alpha_in"],
            "alpha_out": v["alpha_out"],
            "alpha_held": v["alpha_held"],
            "alpha_burned": v["alpha_burned"],
            "alpha_ratio": v["alpha_in/alpha_held"],
            "tao_locked": v["tao_locked"],
            "tao_dereg_excess": v["tao_dereg_excess"],
            "liq_price": v["liq_price"],
            "root_prop": v["root_prop"],
            "yield_4wpct": v["est_yield_per_4week%"],
            "burnpct": MINER_SHARE * v["miner_burn"] / 100,
            # Newer optional fields read by the Part 1 frontend.
            "moving_price": r.moving_price,
            "dereg": r.dereg,
        }
    if block_time is not None:
        doc["block_time"] = block_time
    if settings is not None:
        doc["settings"] = settings
    doc["totals"] = {
        "emission": totals.emission,
        "root_selling": totals.root_selling,
        "burned_as_alpha": totals.burned_as_alpha,
    }
    if horizons is not None:
        doc["horizons"] = horizons
    return json.dumps(doc)


def write_files(directory: Path, files: dict[str, str]) -> None:
    """Write every file to a temp name first, then rename them back to back.

    Each rename is atomic, so a reader never sees half a file, and the CSV and JSON from
    different runs can only be paired for the microseconds between the two renames.
    """
    temps = []
    try:
        for name, text in files.items():
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{name}.", suffix=".tmp")
            temps.append((tmp, directory / name))
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.chmod(tmp, 0o644)
        for tmp, target in temps:
            os.replace(tmp, target)
    finally:
        for tmp, _ in temps:
            Path(tmp).unlink(missing_ok=True)
