# FF build diagnostic: gamma sources and targets on golden2, and the gamma conversion receipts of the step engine
# over <blocks> at step <k> (no sales). Usage: python3 -I -B ffdiag.py <repo> <k> <blocks> <out.json>
import collections
import json
import sys

repo, k, blocks, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
sys.path.insert(0, repo)
from tests.test_closure import load_pair  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.chain.forecast import _opening  # noqa: E402
from dtaostats.chain.step import advance_step  # noqa: E402

p, _, addon, _ = load_pair("golden2")
parent = captured_inputs(p, addon)["parent"]
free = {int(n): v for n, v in addon["pot_free_rao"].items()}
state = _opening(parent, free)
rows = state["subnets"]
record = dict(k=k, blocks=blocks,
              sources={n: [[t, str(w)] for t, w in r["SubnetGammaEmission"]] for n, r in rows.items() if r["SubnetGammaEmission"]},
              arrears_open={n: {str(t): v for t, v in r["UnconvertedGammaEmission"].items()} for n, r in rows.items()
                            if r["UnconvertedGammaEmission"]})
funding = dict.fromkeys(rows, dict(buy_resolves=True, injection_resolves=True, refund_succeeds=True))
status = collections.Counter()
reasons = collections.Counter()
sold = collections.Counter()
done = 0
while done < blocks:
    n = min(k, blocks - done)
    step = advance_step(state, n, funding=funding)
    for c in step["conversions"]:
        status[c["status"]] += 1
        if c["status"] == "retained":
            reasons[c.get("reason")] += 1
        if c["status"] == "minted":
            sold[f'{c["source"]}->{c["target"]}'] += int(c["tao_rao"])
    state = step["next_state"]
    done += n
record.update(status=dict(status), reasons=dict(reasons), tao_by_pair=dict(sold),
              arrears_end={n: {str(t): v for t, v in r["UnconvertedGammaEmission"].items()}
                           for n, r in state["subnets"].items() if r["UnconvertedGammaEmission"]})
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True, indent=1)
print(json.dumps(record, sort_keys=True))
