# FF build: the exact epoch schedule of golden2 over <blocks> (step.epoch_schedule = sim._due + MaxEpochsPerBlock
# deferral, validated against advance_block by tests/test_forecast_step.py), how often the deferral bites, and the
# epoch calls the step engine makes at each k (one per subnet per step window holding >= 1 real epoch, at the
# last of them).
# Usage: python3 -I -B ffsched.py <repo> <blocks> <k,k,...> <out.json>
import json
import sys

repo, blocks, ks, out = sys.argv[1], int(sys.argv[2]), [int(k) for k in sys.argv[3].split(",")], sys.argv[4]
sys.path.insert(0, repo)
from tests.test_closure import load_pair  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.chain.forecast import _opening  # noqa: E402
from dtaostats.chain.step import epoch_schedule  # noqa: E402

p, _, addon, _ = load_pair("golden2")
parent = captured_inputs(p, addon)["parent"]
state = _opening(parent, {int(n): v for n, v in addon["pot_free_rao"].items()})
rows, t = state["subnets"], state["number"]
heights, _, deferrals, _ = epoch_schedule(rows, t, blocks, state["globals"]["MaxEpochsPerBlock"])
per_block = {}
for hs in heights.values():
    for h in hs:
        per_block[h] = per_block.get(h, 0) + 1
record = dict(opening=t, blocks=blocks, max_epochs_per_block=state["globals"]["MaxEpochsPerBlock"],
              real_epochs=sum(len(h) for h in heights.values()), deferrals=deferrals,
              blocks_at_cap=sum(1 for v in per_block.values() if v >= state["globals"]["MaxEpochsPerBlock"]),
              tempo={str(n): rows[n]["Tempo"] for n in heights}, epochs_per_subnet={str(n): len(h) for n, h in heights.items()},
              rule_m_epoch_calls={})
for k in ks:
    record["rule_m_epoch_calls"][str(k)] = sum(len({(h - t - 1) // k for h in hs}) for hs in heights.values())
    # Window by window from the evolving bookkeeping must give the same heights as one pass.
    rws = {n: r.copy() for n, r in rows.items()}
    joined = {n: [] for n in heights}
    for start in range(t, t + blocks, k):
        hs, patches, _, _ = epoch_schedule(rws, start, min(k, t + blocks - start), state["globals"]["MaxEpochsPerBlock"])
        for n, h in hs.items():
            joined[n].extend(h)
        for n, patch in patches.items():
            rws[n].update(patch)
    record.setdefault("windowed_equals_one_pass", {})[str(k)] = joined == heights
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True, indent=1)
print(json.dumps({k: v for k, v in record.items() if k not in ("tempo", "epochs_per_subnet")}, sort_keys=True))
