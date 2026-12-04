# FF build: gross alpha drained per subnet over 7,200 blocks, k = 7200 (one epoch call per subnet, at its last real
# epoch block) against k = 1, with the helpers of tests/test_forecast_step.py.
# Usage: python3 -I -B ffdrain.py <repo> <out.json>
import json
import sys

sys.path.insert(0, sys.argv[1])
from tests.test_forecast_step import DRAIN_RAO_PER_BLOCK, _exact, _stepped  # noqa: E402

heights, deferrals, exact, _ = _exact(7200, (7200,))
_, calls, fast, _, _ = _stepped(7200, 7200)
diff = {n: fast.get(n, 0) - amount for n, amount in exact.items()}
worst = max(diff, key=lambda n: abs(diff[n]))
record = dict(blocks=7200, k=7200, subnets=len(exact), exact_total_rao=str(sum(exact.values())),
              fast_total_rao=str(sum(fast.values())), max_abs_diff_rao=abs(diff[worst]), worst_subnet=worst,
              worst_exact_rao=str(exact[worst]), tolerance_rao=DRAIN_RAO_PER_BLOCK * 7200,
              diff_rao={str(n): d for n, d in sorted(diff.items())},
              real_epochs=sum(len(h) for h in heights.values()), epoch_calls=sum(len(c) for c in calls.values()))
with open(sys.argv[2], "w") as f:
    json.dump(record, f, sort_keys=True, indent=1)
print(json.dumps({k: v for k, v in record.items() if k != "diff_rao"}, sort_keys=True))
