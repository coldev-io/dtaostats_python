# FF build: one line per (k, scenario) from an ffcmp.py JSON: wall seconds at 201600 on 1 core, epoch calls, and
# per horizon the price_drop_pct max/p90 (pp) and the yield p90/max relative error (pct); the bar verdict at 201600.
# Usage: python3 -I -B ffsummary.py <cmp.json> <out.csv>
import csv
import json
import sys

rows = []
for e in sorted(json.load(open(sys.argv[1])), key=lambda e: (e["step_k"], e["scenario"])):
    line = dict(k=e["step_k"], scenario=e["scenario"], s_7200=e["seconds"].get("7200"),
                s_50400=e["seconds"].get("50400"), s_201600=e["seconds"].get("201600"), epoch_calls=e["epoch_calls"],
                real_epochs=e["real_epochs"], deferrals=e["deferrals"])
    verdict = []
    for h in ("7200", "50400", "201600"):
        cols = e["errors"].get(h)
        if not cols:
            continue
        p = cols["price_drop_pct"]
        a = cols["alpha_yield_pct"]
        line.update({f"price_max_pp_{h}": p.get("max_pp"), f"price_p90_pp_{h}": p.get("p90_pp"),
                     f"price_argmax_{h}": p.get("argmax_pp"), f"alpha_p90_rel_{h}": a.get("p90_rel_pct"),
                     f"alpha_max_rel_{h}": a.get("max_rel_pct"), f"compared_{h}": p["compared"],
                     f"undefined_{h}": p["undefined"]})
        name = "net_yield_pct" if e["scenario"] == "root" else "est_yield_pct"
        if h == "201600" and name in cols:
            y = cols[name]
            line.update(yield_col=name, yield_p90_rel_201600=y.get("p90_rel_pct"), yield_max_rel_201600=y.get("max_rel_pct"),
                        yield_max_pp_201600=y.get("max_pp"), yield_p90_pp_201600=y.get("p90_pp"),
                        yield_argmax_rel_201600=y.get("argmax_rel"))
            verdict = [p["bar"]["passed"], y["bar"]["passed"], a["bar"]["passed"]]
    line["bar_201600"] = None if not verdict else all(verdict)
    rows.append(line)
keys = []
for r in rows:
    keys += [k for k in r if k not in keys]
with open(sys.argv[2], "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=keys)
    w.writeheader()
    w.writerows(rows)
for r in rows:
    print(" ".join(f"{k}={round(v, 4) if isinstance(v, float) else v}" for k, v in r.items()))
