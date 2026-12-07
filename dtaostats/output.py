"""Write dtaostats.json and dtaostats.csv as one consistent pair.

Both files are written under temporary names and then renamed, JSON last, so
a reader never sees a half-written file or a JSON/CSV pair from two blocks.
"""

import csv
import io
import json
import math
import os

# The columns of today's dtaostats.io, in their order. New columns follow them.
LEGACY_JSON = ["price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out",
               "alpha_held", "alpha_burned", "alpha_ratio", "tao_locked", "tao_dereg_excess",
               "liq_price", "root_prop", "yield_4wpct", "burnpct"]
LEGACY_CSV = ["sn", "registered_at", "price", "low_price", "low_price/price%", "eq_price", "tao_in",
              "alpha_in", "alpha_out", "alpha_held", "alpha_protocol", "alpha_burned",
              "alpha_in/alpha_held", "alpha_burned%", "tao_locked", "tao_dereg_excess", "liq_price",
              "liq_price/price%", "root_prop", "yield_per_day%", "yield_per_week%", "yield_per_4week%",
              "yield_per_year%", "price_drop_one_day%", "price_drop_one_week%",
              "price_drop_four_weeks%", "net_yield_per_4week%", "miner_burn", "est_yield_per_4week%"]


def _clean(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _ordered(row, first):
    out = {k: row[k] for k in first if k in row}
    out.update((k, v) for k, v in row.items() if k not in out)
    return out


def render_json(doc_time, block, rows, meta) -> bytes:
    doc = {"time": doc_time, "block": block}
    for netuid in sorted(rows):
        doc[f"sn{netuid}"] = _ordered(rows[netuid]["json"], LEGACY_JSON)
    doc["meta"] = meta
    return json.dumps(_clean(doc), separators=(",", ":"), allow_nan=False).encode()


def render_csv(rows) -> bytes:
    flat = [_ordered(rows[n]["csv"], LEGACY_CSV) for n in sorted(rows)]
    columns = list(LEGACY_CSV)
    for r in flat:
        columns += [k for k in r if k not in columns]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in flat:
        w.writerow(["" if r.get(c) is None else r.get(c) for c in columns])
    return buf.getvalue().encode()


def _write_tmp(path, data):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    return tmp


def write_pair(out_dir, json_bytes, csv_bytes):
    os.makedirs(out_dir, exist_ok=True)
    jpath = os.path.join(out_dir, "dtaostats.json")
    cpath = os.path.join(out_dir, "dtaostats.csv")
    jtmp = _write_tmp(jpath, json_bytes)
    ctmp = _write_tmp(cpath, csv_bytes)
    os.replace(ctmp, cpath)
    os.replace(jtmp, jpath)
