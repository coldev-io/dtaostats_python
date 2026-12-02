"""dtaostats.json / dtaostats.csv rendering and atomic writes."""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile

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
]


def render_json(block: int, timestamp: float, metrics: dict, summary: dict, meta: dict) -> str:
    """{time, block, <summary scalars>, sn1: {...}, ..., meta: {...}}.

    Summary numbers are top-level scalars (frontends append those to the summary
    line); run details go in the nested "meta" object.
    """
    doc = {"time": timestamp, "block": block, **summary}
    for netuid in sorted(metrics):
        doc[f"sn{netuid}"] = metrics[netuid]
    doc["meta"] = meta
    return json.dumps(doc, allow_nan=False)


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
    return repr(float(v))


def render_csv(metrics: dict) -> str:
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\n")
    wr.writerow([c for c, _, _ in CSV_COLUMNS])
    for netuid in sorted(metrics):
        wr.writerow([_cell(metrics[netuid], netuid, key, kind) for _, key, kind in CSV_COLUMNS])
    return buf.getvalue()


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
