"""Compare our rows with a dtaostats.io JSON/CSV pair at the same block.

Used by `python -m dtaostats --compare` (needs the site's files and an archive node for
that block) and by the offline tests (recorded pair). Columns are grouped by whether their
definition is unchanged, and each group is checked with ALPHA_OUT=site, which adds back
the site's alpha_out constant, so that only the deliberate differences remain.
"""
from __future__ import annotations

import csv
import io
import json
import math

from . import metrics

# CSV column -> function(row) for the current-state columns.
SAME_DEFINITION = {
    "registered_at": lambda r: r["registered_at"],
    "price": lambda r: r["price"],
    "low_price": lambda r: r["low_price"],
    "eq_price": lambda r: r["eq_price"],
    "tao_in": lambda r: r["tao_in"],
    "alpha_in": lambda r: r["alpha_in"],
    "alpha_held": lambda r: r["alpha_held"],
    "alpha_protocol": lambda r: r["alpha_protocol"],
    "alpha_in/alpha_held": lambda r: r["alpha_ratio"],
    "tao_locked": lambda r: r["tao_locked"],
    "liq_price": lambda r: r["liq_price"],
    "low_price/price%": lambda r: 100 * r["low_price"] / r["price"],
    "liq_price/price%": lambda r: 100 * r["liq_price"] / r["price"],
    # these follow alpha_out, so they match with ALPHA_OUT=site
    "alpha_out": lambda r: r["alpha_out"],
    "alpha_burned": lambda r: r["alpha_burned"],
    "alpha_burned%": lambda r: 100 * r["alpha_burned"] / r["alpha_out"],
    "root_prop": lambda r: r["root_prop"],
    "yield_per_day%": lambda r: r["yield_day"],
    "yield_per_week%": lambda r: 7 * r["yield_day"],
    "yield_per_4week%": lambda r: 28 * r["yield_day"],
    "yield_per_year%": lambda r: 365.25 * r["yield_day"],
    "tao_dereg_excess": lambda r: r["tao_dereg_excess"],
}
JSON_SAME = {"trading_price": lambda r: r["trading_price"]}
FOUR_DECIMALS = {"low_price/price%", "liq_price/price%", "alpha_burned%", "yield_per_day%",
                 "yield_per_week%", "yield_per_4week%", "yield_per_year%"}
CHANGED = ["miner_burn", "price_drop_one_day%", "price_drop_one_week%", "price_drop_four_weeks%",
           "net_yield_per_4week%", "est_yield_per_4week%"]


def load_site(csv_text: str, json_text: str) -> tuple[dict, dict, list[str]]:
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    header = next(csv.reader(io.StringIO(csv_text)))
    return {int(r["sn"]): r for r in rows}, json.loads(json_text), header


def compare_rows(snap: dict, site_csv: str, site_json: str, alpha_out: str = "site") -> dict:
    site, sj, header = load_site(site_csv, site_json)
    ours = metrics.subnet_rows(snap, alpha_out)["rows"]
    report = {"block": sj.get("block"), "rows_site": len(site), "rows_ours": len(ours),
              "same_rows": sorted(site) == sorted(ours), "columns": {}}
    site_order = [int(k[2:]) for k in sj if k.startswith("sn")]
    ours_order = [r["netuid"] for r in sorted(ours.values(), key=lambda r: (r["price"], r["netuid"]))]
    report["same_order"] = site_order == ours_order
    for col, f in SAME_DEFINITION.items():
        worst = (0.0, None)
        exact4 = 0
        skipped = 0
        for n, srow in site.items():
            if n not in ours:
                continue
            if col.startswith("yield_") and abs(ours[n]["emission_weights"]["validator"] - metrics.V0) > 1e-12:
                skipped += 1  # the site uses a flat 41% validator slot; we use the subnet's own
                continue
            mine = float(f(ours[n]))
            theirs = float(srow[col])
            if col.startswith("yield_"):
                # 4-decimal cells: relative difference beyond the rounding of the cell
                err = max(0.0, abs(mine - theirs) - 0.00005) / abs(theirs) if theirs else abs(mine)
            elif col in FOUR_DECIMALS:
                ok = f"{mine:.4f}" == srow[col] or abs(mine - theirs) <= 0.00005 + 1e-12
                exact4 += ok
                err = 0.0 if ok else abs(mine - theirs)
            else:
                err = abs(mine - theirs) / abs(theirs) if theirs else abs(mine)
            if err > worst[0]:
                worst = (err, n)
        kind = "rel" if col.startswith("yield_") or col not in FOUR_DECIMALS else "4dp"
        report["columns"][col] = {"max_rel_err": worst[0], "worst_sn": worst[1], "skipped": skipped,
                                  "kind": kind}
    for key, f in JSON_SAME.items():
        worst = (0.0, None)
        for n in site:
            if n in ours and f"sn{n}" in sj:
                theirs = sj[f"sn{n}"][key]
                mine = f(ours[n])
                err = abs(mine - theirs) / abs(theirs) if theirs else abs(mine)
                if err > worst[0]:
                    worst = (err, n)
        report["columns"]["json:" + key] = {"max_rel_err": worst[0], "worst_sn": worst[1], "kind": "rel"}
    # miner_burn: the chain's MinerBurned against the site's figure
    mb = []
    for n, srow in site.items():
        if n in ours:
            floored = math.floor(ours[n]["miner_burned"] * 65535) / 65535 * 100
            if abs(floored - float(srow["miner_burn"])) > 0.00005 + 1e-9:
                mb.append(n)
    report["miner_burn_differs_on"] = mb
    report["site_header"] = header
    return report


def format_report(rep: dict) -> str:
    lines = [f"dtaostats.io block {rep['block']}: rows site {rep['rows_site']} ours {rep['rows_ours']} "
             f"(same set {rep['same_rows']}, same order {rep['same_order']})"]
    for col, c in rep["columns"].items():
        if c["kind"] == "4dp":
            note = f" ({c['skipped']} subnets with their own validator slot left out)" if c.get("skipped") else ""
            lines.append(f"  {col:24s} {'same at 4 decimals' if c['max_rel_err'] == 0 else 'max abs diff %.6f (sn%s)' % (c['max_rel_err'], c['worst_sn'])}{note}")
        else:
            note = f", {c['skipped']} subnets with their own validator slot left out" if c.get("skipped") else ""
            lines.append(f"  {col:24s} max relative difference {c['max_rel_err']:.2e}" +
                         (f" (sn{c['worst_sn']}{note})" if c["worst_sn"] is not None else ""))
    lines.append(f"  miner_burn (MinerBurned, floored to 1/65535) differs on: {rep['miner_burn_differs_on'] or 'none'}")
    return "\n".join(lines)
