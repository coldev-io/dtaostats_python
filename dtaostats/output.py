"""dtaostats.json / dtaostats.csv rendering and atomic writes."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import tempfile

from .metrics import forecast_keys, is_forecast_key

# Columns of the original dtaostats.csv that we reproduce, in their order, followed by
# additions. (column, metric key, kind): kind "pct" -> 4 decimals, "ratio" -> a/b*100.
CSV_COLUMNS = [
    ("sn", None, "netuid"),
    ("registered_at", "registered_at", "int"),
    ("price", "price", "num"),
    ("low_price", "low_price", "num"),
    ("low_price/price%", ("low_price", "price"), "ratio"),
    ("eq_price", "eq_price", "num"),
    ("tao_in", "tao_in", "num"),
    ("alpha_in", "alpha_in", "num"),
    ("alpha_out", "alpha_out", "num"),
    ("alpha_held", "alpha_held", "num"),
    ("alpha_protocol", "alpha_protocol", "num"),
    ("alpha_burned", "alpha_burned", "num"),
    ("alpha_in/alpha_held", "alpha_ratio", "num"),
    ("alpha_burned%", ("alpha_burned", "alpha_out"), "ratio"),
    ("tao_locked", "tao_locked", "num"),
    ("tao_dereg_excess", "tao_dereg_excess", "num"),
    ("liq_price", "liq_price", "num"),
    ("liq_price/price%", ("liq_price", "price"), "ratio"),
    ("root_prop", "root_prop", "num"),
    ("yield_per_day%", "yield_per_day", "pct"),
    ("yield_per_week%", "yield_per_week", "pct"),
    ("yield_per_4week%", "yield_per_4week", "pct"),
    ("yield_per_year%", "yield_per_year", "pct"),
    ("price_drop_one_day%", "price_drop_one_day", "pct"),
    ("price_drop_one_week%", "price_drop_one_week", "pct"),
    ("price_drop_four_weeks%", "price_drop_four_weeks", "pct"),
    ("net_yield_per_4week%", "net_yield_per_4week", "pct"),
    ("miner_burn", "miner_burn", "pct"),
    ("est_yield_per_4week%", "est_yield_per_4week", "pct"),
    ("TH", "TH", "num"),
    ("TH0f", "TH0f", "num"),
    ("w2", "balancer_weight_tao", "num"),
    ("X1", "X1", "num"),
    ("X2", "X2", "num"),
    ("stakef", "stakef", "num"),
    ("phi", "phi", "num"),
    ("adebt", "adebt", "num"),
    ("abought", "abought", "num"),
    ("underwater", "underwater", "bool"),
    # --- additions ---
    ("trading_price", "trading_price", "num"),
    ("moving_price", "moving_price", "num"),
    ("dereg_rank", "dereg_rank", "int"),
    ("immune", "immune", "bool"),
    ("immune_days_left", "immune_days_left", "pct"),
    ("dereg_unfavorable", "dereg_unfavorable", "bool"),
    ("alpha_staked", "alpha_staked", "num"),
    ("alpha_pending", "alpha_pending", "num"),
    ("alpha_burned_counter", "alpha_burned_counter", "num"),
    ("tao_emission", "tao_emission", "num"),
    ("tao_in_emission", "tao_in_emission", "num"),
    ("chain_buy_tao", "chain_buy_tao", "num"),
    ("alpha_emission", "alpha_emission", "num"),
    ("owner_share", "owner_share", "num"),
    ("validator_share", "validator_share", "num"),
    ("miner_share", "miner_share", "num"),
    ("burn_share", "burn_share", "num"),
    ("recycle_share", "recycle_share", "num"),
    ("root_share", "root_share", "num"),
    ("burnpct", "burnpct", "num"),
    ("price_drop_four_weeks_no_root_sell%", "price_drop_four_weeks_no_root_sell", "pct"),
    ("net_yield_per_4week_no_root_sell%", "net_yield_per_4week_no_root_sell", "pct"),
    ("takeover_possible", "takeover_possible", "bool"),
    ("takeover_alpha", "takeover_alpha", "num"),
    ("takeover_tao", "takeover_tao", "num"),
    ("yield_4wpct", "yield_4wpct", "num"),
    ("alpha_in_emission", "alpha_in_emission", "num"),
    ("gamma_share", "gamma_share", "num"),
    ("gamma_targets", "gamma_targets", "str"),
    ("dividend_stake", "dividend_stake", "num"),
    ("validator_take", "validator_take", "num"),
    ("emitting", "emitting", "bool"),
    ("owner_lock_refund", "owner_lock_refund", "bool"),
    ("age_days", "age_days", "pct"),
    ("owner", "owner", "str"),
]

# Per-subnet keys of dtaostats.json by default: the original JSON's keys, the metric
# columns of the original CSV, and what a page needs for the dereg and takeover markers.
# Everything else (emission diagnostics, takeover-simulation inputs, strings) is in the
# CSV always and in the JSON with --json-extras. SCHEMA.md lists every key.
JSON_CORE = (
    # original dtaostats.json
    "price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out", "alpha_held",
    "alpha_burned", "alpha_ratio", "tao_locked", "tao_dereg_excess", "liq_price", "root_prop",
    "yield_4wpct", "burnpct",
    # original dtaostats.csv (CSV column = key + "%" where the column is a percentage)
    "registered_at", "eq_price", "alpha_protocol", "yield_per_day", "yield_per_week",
    "yield_per_4week", "yield_per_year", "price_drop_one_day", "price_drop_one_week",
    "price_drop_four_weeks", "net_yield_per_4week", "miner_burn", "est_yield_per_4week",
    "underwater",
    # additions
    "moving_price", "dereg_rank", "immune", "dereg_unfavorable",
    "price_drop_four_weeks_no_root_sell", "net_yield_per_4week_no_root_sell",
    "takeover_possible",
)


def _in_json(key: str, extras: bool) -> bool:
    # forecast keys of any --horizons are core (the defaults are listed in JSON_CORE)
    return extras or key in JSON_CORE or is_forecast_key(key)


def _round(m: dict) -> dict:
    # Simulated values carry model error far above 1e-7; 7 significant digits are plenty.
    return {k: float(f"{v:.7g}") if is_forecast_key(k) and isinstance(v, float) else v
            for k, v in m.items()}


def csv_columns(metrics: dict) -> list:
    """CSV_COLUMNS for the keys present: forecast columns of horizons that were not
    simulated are dropped, those of other horizons appended (percent, like the original's)."""
    present = {k for m in metrics.values() for k in m}
    covered = {key for _, key, _ in CSV_COLUMNS if isinstance(key, str)}
    cols = [c for c in CSV_COLUMNS
            if not (isinstance(c[1], str) and is_forecast_key(c[1]) and c[1] not in present)]
    first = next(iter(metrics.values()), {})
    cols += [(f"{k}%", k, "pct") for k in first if is_forecast_key(k) and k not in covered]
    return cols


def render_json(block: int, timestamp: float, metrics: dict, summary: dict, meta: dict,
                extras: bool = False) -> str:
    """{time, block, <summary scalars>, sn1: {...}, ..., meta: {...}}.

    Summary numbers are top-level scalars (frontends append those to the summary
    line); run details go in the nested "meta" object. Per subnet only JSON_CORE
    keys unless `extras`.
    """
    doc = {"time": timestamp, "block": block, **summary}
    for netuid in sorted(metrics):
        m = metrics[netuid]
        doc[f"sn{netuid}"] = _round({k: v for k, v in m.items() if _in_json(k, extras)})
    doc["meta"] = meta
    return json.dumps(doc, allow_nan=False, separators=(",", ":"))


def _cell(m: dict, netuid: int, key, kind: str) -> str:
    if kind == "netuid":
        return str(netuid)
    if kind == "ratio":
        a, b = m.get(key[0]), m.get(key[1])
        return f"{100.0 * a / b:.4f}" if a is not None and b else ""
    v = m.get(key)
    if v is None:
        return ""
    if kind == "pct":
        return f"{v:.4f}"
    if kind == "bool":
        return str(bool(v))
    if kind == "int":
        return str(int(v))
    if kind == "str":
        return str(v)
    return repr(float(v))


def render_csv(metrics: dict, block: int | None = None) -> str:
    """One row per subnet. With ``block``, a last column "block" says which block every
    row is from (the same as the JSON's "block")."""
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\n")
    columns = csv_columns(metrics)
    tail = [] if block is None else [str(block)]
    wr.writerow([c for c, _, _ in columns] + (["block"] if tail else []))
    for netuid in sorted(metrics):
        wr.writerow([_cell(metrics[netuid], netuid, key, kind) for _, key, kind in columns] + tail)
    return buf.getvalue()


class IncompleteOutput(ValueError):
    """A document would lack a key or carry a non-finite forecast value: not written."""


def check_complete(metrics: dict, horizons) -> None:
    """Every subnet has the same keys, including every forecast key of ``horizons``, and
    every forecast value is a finite number. Raises IncompleteOutput otherwise, so that
    the previous complete files stay in place."""
    if not metrics:
        raise IncompleteOutput("no subnets")
    want = set(forecast_keys(horizons))
    keys = set(next(iter(metrics.values())))
    missing = want - keys
    if missing:
        raise IncompleteOutput(f"forecast keys missing: {sorted(missing)}")
    for netuid, m in metrics.items():
        if set(m) != keys:
            raise IncompleteOutput(f"sn{netuid}: keys differ: {sorted(set(m) ^ keys)}")
        bad = [k for k in want if not (isinstance(m[k], float) and math.isfinite(m[k]))]
        if bad:
            raise IncompleteOutput(f"sn{netuid}: no finite value for {sorted(bad)}")


def prune_per_block(directory: str, keep: int):
    """Delete the oldest <block>.json files beyond the newest ``keep`` (0 keeps all)."""
    if keep <= 0:
        return
    blocks = sorted(int(f[:-5]) for f in os.listdir(directory)
                    if f.endswith(".json") and f[:-5].isdigit())
    for b in blocks[:max(len(blocks) - keep, 0)]:
        try:
            os.remove(os.path.join(directory, f"{b}.json"))
        except FileNotFoundError:
            pass


def write_pair_atomic(json_path: str, js: str, csv_path: str, cs: str):
    """Write both files in full beside their targets, then rename them in place, CSV
    first. Neither file is ever partial, and once the JSON of a block is visible the
    CSV of that block is too (both carry the block number)."""
    tmp = [_write_tmp(csv_path, cs), _write_tmp(json_path, js)]
    try:
        os.replace(tmp[0], csv_path)
        tmp[0] = None
        os.replace(tmp[1], json_path)
        tmp[1] = None
    finally:
        for t in tmp:
            if t is not None:
                os.unlink(t)


def _write_tmp(path: str, text: str) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=os.path.basename(path))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def write_atomic(path: str, text: str):
    """Write next to the target and rename, so readers never see a partial file."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=os.path.basename(path))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
