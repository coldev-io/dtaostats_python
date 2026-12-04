# FF build r2: one line per (k, scenario, subset) from an ffcmp2.py JSON, with r1's summary columns (wall seconds on
# 1 core, price_drop_pct max/p90 pp with argmax, alpha_yield p90/max relative pct, compared/undefined per horizon, the
# yield column at 201600, the bar verdict at 201600) plus, per horizon, the yield column's max/p90 relative pct with
# argmax and alpha's argmax. subset "all" = every subnet; "null_started" = Null by key value, then started.
# compared_<h> = how many subnets that line compares at that horizon (price_drop_pct; rel_compared_* for yields).
# Epoch counters are not in forecast()'s result: epoch_calls / real_epochs / deferrals are empty in r2.
# Usage: python3 -I -B ffsummary2.py <cmp.json> <out.csv>
import csv
import json
import sys

doc = json.load(open(sys.argv[1]))
rows = []
for e in sorted(doc["runs"], key=lambda e: (e["step_k"], e["scenario"])):
    name = "net_yield_pct" if e["scenario"] == "root" else "est_yield_pct"
    for subset in ("all", "null_started"):
        line = dict(k=e["step_k"], scenario=e["scenario"], subset=subset, s_7200=e["seconds"].get("7200"),
                    s_50400=e["seconds"].get("50400"), s_201600=e["seconds"].get("201600"), epoch_calls=None,
                    real_epochs=None, deferrals=None)
        verdict = []
        for h in ("7200", "50400", "201600"):
            cols = e["errors"].get(h, {}).get(subset)
            if not cols:
                continue
            p, a, y = cols["price_drop_pct"], cols["alpha_yield_pct"], cols.get(name, {})
            line.update({f"price_max_pp_{h}": p.get("max_pp"), f"price_p90_pp_{h}": p.get("p90_pp"),
                         f"price_argmax_{h}": p.get("argmax_pp"), f"alpha_p90_rel_{h}": a.get("p90_rel_pct"),
                         f"alpha_max_rel_{h}": a.get("max_rel_pct"), f"compared_{h}": p["compared"],
                         f"undefined_{h}": p["undefined"], f"alpha_argmax_rel_{h}": a.get("argmax_rel"),
                         f"alpha_rel_compared_{h}": a.get("rel_compared"), f"yield_max_rel_{h}": y.get("max_rel_pct"),
                         f"yield_p90_rel_{h}": y.get("p90_rel_pct"), f"yield_argmax_rel_{h}": y.get("argmax_rel"),
                         f"yield_rel_compared_{h}": y.get("rel_compared"), "subnets_in_subset": p["subnets_in_subset"]})
            if h == "201600" and y:
                line.update(yield_col=name, yield_p90_rel_201600=y.get("p90_rel_pct"),
                            yield_max_rel_201600=y.get("max_rel_pct"), yield_max_pp_201600=y.get("max_pp"),
                            yield_p90_pp_201600=y.get("p90_pp"), yield_argmax_rel_201600=y.get("argmax_rel"))
                if subset == "all":
                    verdict = [p["bar"]["passed"], y["bar"]["passed"], a["bar"]["passed"]]
        line["yield_col"] = name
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
