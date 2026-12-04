# FF build: error table of fast (step_k > 1) runs against the k = 1 references, both in p2ref.py format.
# Usage: python3 -I -B ffcmp.py <out prefix> <ref root json> <ref root_miner json> <fast json> [<fast json> ...]
# Writes <prefix>.json (full table) and <prefix>.csv (one row per run, horizon, column).
# p90 = nearest rank: the ceil(0.9 N)-th smallest absolute error. Relative error = |fast - exact| / |exact| in pct,
# over subnets with exact != 0. Undefined = a cell that is null in either run, or absent from the fast run.
import csv
import json
import math
import sys

prefix, ref_paths, fast_paths = sys.argv[1], {"root": sys.argv[2], "root_miner": sys.argv[3]}, sys.argv[4:]
BAR = {"price_drop_pct": ("pp", 0.5, 2.0), "net_yield_pct": ("rel", 1.0, None), "est_yield_pct": ("rel", 1.0, None),
       "alpha_yield_pct": ("rel", 1.0, None)}


def rank90(values):
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1] if ordered else None


def table(ref, fast):
    out = {}
    for h, exact_cells in sorted(ref["horizons"].items(), key=lambda x: int(x[0])):
        if h not in fast["horizons"]:
            continue
        cols = sorted({c for cells in exact_cells.values() for c in cells})
        out[h] = {}
        for col in cols:
            pp, rel, undefined = {}, {}, 0
            for n, cells in exact_cells.items():
                e = cells.get(col)
                f = fast["horizons"][h].get(n, {}).get(col)
                if e is None or f is None:
                    undefined += 1
                    continue
                pp[n] = abs(f - e)
                if e != 0:
                    rel[n] = 100 * abs(f - e) / abs(e)
            row = dict(compared=len(pp), undefined=undefined)
            if pp:
                worst = max(pp, key=pp.get)
                row.update(max_pp=pp[worst], p90_pp=rank90(pp.values()), argmax_pp=worst,
                           exact_at_argmax=exact_cells[worst][col], fast_at_argmax=fast["horizons"][h][worst][col])
            if rel:
                worst = max(rel, key=rel.get)
                row.update(rel_compared=len(rel), max_rel_pct=rel[worst], p90_rel_pct=rank90(rel.values()),
                           argmax_rel=worst)
            kind, p90_bar, max_bar = BAR.get(col, (None, None, None))
            if kind == "pp" and pp:
                row["bar"] = dict(p90_pp_le=p90_bar, max_pp_le=max_bar,
                                  passed=row["p90_pp"] <= p90_bar and row["max_pp"] <= max_bar)
            elif kind == "rel" and rel:
                row["bar"] = dict(p90_rel_pct_le=p90_bar, passed=row["p90_rel_pct"] <= p90_bar)
            out[h][col] = row
    return out


results, lines = [], []
for path in fast_paths:
    with open(path) as f:
        fast = json.load(f)
    with open(ref_paths[fast["scenario"]]) as f:
        ref = json.load(f)
    audit = fast.get("audit", {})
    entry = dict(fast=path, ref=ref_paths[fast["scenario"]], scenario=fast["scenario"], step_k=fast["step_k"],
                 seconds=fast["seconds"], total_seconds=fast.get("total_seconds"),
                 epoch_calls=audit.get("epoch_calls"), real_epochs=audit.get("real_epochs"),
                 deferrals=audit.get("deferrals"), steps=audit.get("steps"), ref_horizons=sorted(ref["horizons"], key=int),
                 errors=table(ref, fast))
    results.append(entry)
    for h, cols in entry["errors"].items():
        for col, row in cols.items():
            lines.append(dict(scenario=entry["scenario"], step_k=entry["step_k"], horizon=h, column=col,
                              seconds_at_horizon=entry["seconds"].get(h), epoch_calls=entry["epoch_calls"],
                              compared=row["compared"], undefined=row["undefined"], max_pp=row.get("max_pp"),
                              p90_pp=row.get("p90_pp"), argmax_pp=row.get("argmax_pp"),
                              max_rel_pct=row.get("max_rel_pct"), p90_rel_pct=row.get("p90_rel_pct"),
                              argmax_rel=row.get("argmax_rel"), bar_passed=row.get("bar", {}).get("passed")))
with open(prefix + ".json", "w") as f:
    json.dump(results, f, indent=1, sort_keys=True)
with open(prefix + ".csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(lines[0]) if lines else ["empty"])
    w.writeheader()
    w.writerows(lines)
for line in lines:
    print(",".join(str(v if not isinstance(v, float) else round(v, 4)) for v in line.values()))
