# FF build: summarize the k = 1 byte-identity runs (ffident.sh) into one JSON verdict per scenario and length.
# Usage: python3 -I -B ffidentsum.py <out.json> <ident json> ...
import json
import sys

out, paths = sys.argv[1], sys.argv[2:]
runs = [json.load(open(p)) | {"file": p} for p in paths]
groups = {}
for r in runs:
    groups.setdefault(f'{r["scenario"]}-{r["blocks"]}', []).append(r)
summary = {}
for key, rs in sorted(groups.items()):
    old = [r for r in rs if r["repo"] == "/root/p2/repo"]
    new = [r for r in rs if r["repo"] != "/root/p2/repo"]
    summary[key] = dict(old=[r["sha256"] for r in old], new={r["mode"]: r["sha256"] for r in new},
                        identical=bool(old and new) and len({r["sha256"] for r in rs}) == 1,
                        bytes=sorted({r["bytes"] for r in rs}), files=[r["file"] for r in rs])
record = dict(all_identical=all(v["identical"] for v in summary.values()), groups=summary)
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True, indent=1)
print(json.dumps({k: (v["identical"], v["bytes"], sorted(v["new"])) for k, v in summary.items()}),
      "ALL IDENTICAL" if record["all_identical"] else "DIFFERENCE")
