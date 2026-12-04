# FF build r2: error table of fast (step_k > 1) runs against the k = 1 references on the loop's real parent, all in
# ffloop.py format. Two subsets per row: "all" = every subnet in the reference cells, "null_started" = netuids whose
# SubtensorModule.SubnetEpochConsensus key value is Null in the parent (read here from the key, as ffloop.py does),
# then started (FirstEmissionBlockNumber set). Every line carries how many subnets it compares.
# Usage: python3 -I -B ffcmp2.py <repo> <out prefix> <ref root json> <ref root_miner json> <fast json> [...]
# Writes <prefix>.json (full table) and <prefix>.csv (one row per run, horizon, subset, column).
# p90 = nearest rank: the ceil(0.9 N)-th smallest absolute error. Relative error = |fast - exact| / |exact| in pct,
# over subnets with exact != 0. Undefined = a cell that is null in either run, or absent from the fast run.
import csv
import json
import math
import sys

repo, prefix = sys.argv[1], sys.argv[2]
ref_paths, fast_paths = {"root": sys.argv[3], "root_miner": sys.argv[4]}, sys.argv[5:]
sys.path.insert(0, repo)
from dtaostats import reads  # noqa: E402
from dtaostats.chain.forecast import _unpack  # noqa: E402
from dtaostats.forecast import adapter  # noqa: E402
from dtaostats.rpc import Client  # noqa: E402
from tests.fakes import GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode  # noqa: E402

node, clock = FakeNode(), FakeClock()
client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
parent = adapter.parent(reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID)))
rows = {str(n): _unpack(r) for n, r in parent["subnets"].items()}
null_by_key = sorted((n for n, r in rows.items() if r.get("SubnetEpochConsensus") == "Null"), key=int)
null_started = [n for n in null_by_key if rows[n].get("FirstEmissionBlockNumber") is not None]
BAR = {"price_drop_pct": ("pp", 0.5, 2.0), "net_yield_pct": ("rel", 1.0, None), "est_yield_pct": ("rel", 1.0, None),
       "alpha_yield_pct": ("rel", 1.0, None)}


def rank90(values):
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1] if ordered else None


def errors(exact_cells, fast_cells, col, netuids):
    pp, rel, undefined = {}, {}, 0
    for n in netuids:
        e = exact_cells.get(n, {}).get(col)
        f = fast_cells.get(n, {}).get(col)
        if e is None or f is None:
            undefined += 1
            continue
        pp[n] = abs(f - e)
        if e != 0:
            rel[n] = 100 * abs(f - e) / abs(e)
    row = dict(subnets_in_subset=len(netuids), compared=len(pp), undefined=undefined)
    if pp:
        worst = max(pp, key=pp.get)
        row.update(max_pp=pp[worst], p90_pp=rank90(pp.values()), argmax_pp=worst,
                   exact_at_argmax=exact_cells[worst][col], fast_at_argmax=fast_cells[worst][col])
    if rel:
        worst = max(rel, key=rel.get)
        row.update(rel_compared=len(rel), max_rel_pct=rel[worst], p90_rel_pct=rank90(rel.values()), argmax_rel=worst)
    kind, p90_bar, max_bar = BAR.get(col, (None, None, None))
    if kind == "pp" and pp:
        row["bar"] = dict(p90_pp_le=p90_bar, max_pp_le=max_bar,
                          passed=row["p90_pp"] <= p90_bar and row["max_pp"] <= max_bar)
    elif kind == "rel" and rel:
        row["bar"] = dict(p90_rel_pct_le=p90_bar, passed=row["p90_rel_pct"] <= p90_bar)
    return row


def table(ref, fast):
    out = {}
    for h, exact_cells in sorted(ref["horizons"].items(), key=lambda x: int(x[0])):
        if h not in fast["horizons"]:
            continue
        cols = sorted({c for cells in exact_cells.values() for c in cells})
        subsets = {"all": sorted(exact_cells, key=int), "null_started": null_started}
        out[h] = {s: {c: errors(exact_cells, fast["horizons"][h], c, ns) for c in cols} for s, ns in subsets.items()}
    return out


results, lines = [], []
for path in fast_paths:
    with open(path) as f:
        fast = json.load(f)
    with open(ref_paths[fast["scenario"]]) as f:
        ref = json.load(f)
    for run in (fast, ref):
        if [str(n) for n in run["null_consensus"]] != null_by_key:
            raise SystemExit(f"null list differs from the key: {run['null_consensus']} vs {null_by_key}")
    entry = dict(fast=path, ref=ref_paths[fast["scenario"]], scenario=fast["scenario"], step_k=fast["step_k"],
                 parent=fast["parent"], seconds=fast["seconds"], total_seconds=fast.get("total_seconds"),
                 ref_seconds=ref["seconds"], ref_horizons=sorted(ref["horizons"], key=int),
                 null_by_key=null_by_key, null_started=null_started, errors=table(ref, fast))
    results.append(entry)
    for h, subsets in entry["errors"].items():
        for subset, cols in subsets.items():
            for col, row in cols.items():
                lines.append(dict(scenario=entry["scenario"], step_k=entry["step_k"], horizon=h, subset=subset,
                                  column=col, seconds_at_horizon=entry["seconds"].get(h),
                                  ref_seconds_at_horizon=entry["ref_seconds"].get(h),
                                  subnets_in_subset=row["subnets_in_subset"], compared=row["compared"],
                                  undefined=row["undefined"], max_pp=row.get("max_pp"), p90_pp=row.get("p90_pp"),
                                  argmax_pp=row.get("argmax_pp"), rel_compared=row.get("rel_compared"),
                                  max_rel_pct=row.get("max_rel_pct"), p90_rel_pct=row.get("p90_rel_pct"),
                                  argmax_rel=row.get("argmax_rel"), bar_passed=row.get("bar", {}).get("passed")))
with open(prefix + ".json", "w") as f:
    json.dump(dict(null_by_key=null_by_key, null_started=null_started, runs=results), f, indent=1, sort_keys=True)
with open(prefix + ".csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(lines[0]) if lines else ["empty"])
    w.writeheader()
    w.writerows(lines)
print(f"null_by_key={null_by_key} null_started={null_started}")
for line in lines:
    print(",".join(str(v if not isinstance(v, float) else round(v, 4)) for v in line.values()))
