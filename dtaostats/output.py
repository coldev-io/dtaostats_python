"""Writers: schema 2 JSON (read by the dtaostats frontend) and the legacy
dtaostats.json / dtaostats.csv formats of the current site.

Files are written to a temporary name and renamed, so a reader never sees a
half-written file.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import __version__
from .chain import Snapshot
from .metrics import Results

SCHEMA_VERSION = 2


def _clean(value):
    """JSON-safe: numpy scalars to Python, NaN/inf to None, round floats."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        v = float(value)
        return float(f"{v:.12g}") if math.isfinite(v) else None
    return value


def check_writable(out_dir: Path) -> None:
    """Fail at start-up, not after the first simulation, if out_dir is read-only."""
    out_dir.mkdir(parents=True, exist_ok=True)
    probe = out_dir / ".write-test"
    probe.write_text("")
    probe.unlink()


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def schema2(snap: Snapshot, results: Results, simulation: dict) -> dict:
    return _clean({
        "schema_version": SCHEMA_VERSION,
        "block": snap.block,
        "block_hash": snap.block_hash,
        "generated_at": datetime.fromtimestamp(snap.timestamp, timezone.utc)
        .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "generator": f"dtaostats_python {__version__}",
        "simulation": simulation,
        "chain": {
            "network_immunity_period": snap.network_immunity_period,
            "tao_in_refund_block": snap.tao_in_refund_block,
            "subnet_limit": snap.subnet_limit,
            "gamma_enabled": snap.gamma_enabled,
        },
        "totals": results.totals,
        "subnets": results.rows,
    })


# ----------------------------------------------------------- legacy ------

LEGACY_CSV_COLUMNS = [
    "sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in",
    "alpha_in", "alpha_out", "alpha_held", "alpha_protocol", "alpha_burned",
    "alpha_in/alpha_held", "alpha_burned%", "tao_locked", "tao_dereg_excess", "liq_price",
    "liq_price/price%", "root_prop", "yield_per_day%", "yield_per_week%", "yield_per_4week%",
    "yield_per_year%", "price_drop_one_day%", "price_drop_one_week%",
    "price_drop_four_weeks%", "net_yield_per_4week%", "miner_burn", "est_yield_per_4week%",
]


def _legacy_burned(row: dict) -> float:
    # Legacy "alpha_burned" is everything in alpha_out that no holder owns.
    return row["alpha_out"] - row["alpha_held"]


def legacy_json(snap: Snapshot, results: Results, miner_shares: dict[int, float]) -> dict:
    doc: dict = {"time": snap.timestamp, "block": snap.block}
    for row in sorted(results.rows, key=lambda r: r["price"]):
        n = row["netuid"]
        doc[f"sn{n}"] = _clean({
            "price": row["tao_in"] / row["alpha_in"] if row["alpha_in"] else 0.0,
            "trading_price": row["price"],
            "low_price": row["low_price"],
            "tao_in": row["tao_in"],
            "alpha_in": row["alpha_in"],
            "alpha_out": row["alpha_out"],
            "alpha_held": row["alpha_held"],
            "alpha_burned": _legacy_burned(row),
            "alpha_ratio": row["alpha_ratio"],
            "tao_locked": row["tao_locked"],
            "tao_dereg_excess": row["tao_dereg_excess"],
            "liq_price": row["liq_price"],
            "root_prop": row["root_prop"],
            "yield_4wpct": row["est_yield_4w"],
            # fraction of the subnet's alpha emission that is burned via miners
            "burnpct": miner_shares.get(n, 0.0) * row["miner_burn"] / 100,
        })
    return doc


def legacy_csv(results: Results) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(LEGACY_CSV_COLUMNS)
    fmt = lambda v: "" if v is None else (f"{v:.4f}" if isinstance(v, float) else v)  # noqa: E731
    raw = lambda v: "" if v is None else repr(float(v))  # noqa: E731
    for row in sorted(results.rows, key=lambda r: r["price"]):
        y, d = row["yield"], row["price_drop"]
        burned = _legacy_burned(row)
        writer.writerow([
            row["netuid"], row["registered_at"], raw(row["price"]), raw(row["low_price"]),
            fmt(row["low_pct"]), raw(row["eq_price"]), raw(row["tao_in"]), raw(row["alpha_in"]),
            raw(row["alpha_out"]), raw(row["alpha_held"]), raw(row["alpha_protocol"]),
            raw(burned), raw(row["alpha_ratio"]),
            fmt(burned / row["alpha_out"] * 100 if row["alpha_out"] else None),
            raw(row["tao_locked"]), raw(row["tao_dereg_excess"]), raw(row["liq_price"]),
            fmt(row["liq_pct"]), raw(row["root_prop"]), fmt(y.get("day")), fmt(y.get("week")),
            fmt(y.get("four_weeks")), fmt(y.get("year")), fmt(d.get("day")), fmt(d.get("week")),
            fmt(d.get("four_weeks")), fmt(row["net_yield_4w"]), fmt(row["miner_burn"]),
            fmt(row["est_yield_4w"]),
        ])
    return buf.getvalue()


def write_all(out_dir: Path, snap: Snapshot, results: Results, simulation: dict,
              legacy: bool, miner_shares: dict[int, float]) -> list[Path]:
    written = []
    path = out_dir / "dtaostats.json"
    atomic_write(path, json.dumps(schema2(snap, results, simulation), allow_nan=False,
                                  ensure_ascii=False, separators=(",", ":")))
    written.append(path)
    if legacy:
        legacy_dir = out_dir / "legacy"
        p_json = legacy_dir / "dtaostats.json"
        atomic_write(p_json, json.dumps(legacy_json(snap, results, miner_shares), allow_nan=False))
        p_csv = legacy_dir / "dtaostats.csv"
        atomic_write(p_csv, legacy_csv(results))
        written += [p_json, p_csv]
    return written
