# FF build r2: the step audit counters (epoch_calls, real_epochs, deferrals, steps, unresolved_epoch_slots) of a
# forecast() run on the loop's real parent, which forecast()'s result does not carry. Runs the same forecast() call as
# ffloop.py, with chain.forecast.run_scenario wrapped to keep the audit it returns (the call itself is unchanged).
# Usage: python3 -I -B ffaudit2.py <repo> <scenario> <horizons, comma> <step_k> <out.json>
import json
import sys
import time

repo, scenario, horizons = sys.argv[1], sys.argv[2], tuple(int(h) for h in sys.argv[3].split(","))
step, out = int(sys.argv[4]), sys.argv[5]
sys.path.insert(0, repo)
from dtaostats import reads  # noqa: E402
from dtaostats.chain import forecast as F  # noqa: E402
from dtaostats.forecast import adapter  # noqa: E402
from dtaostats.rpc import Client  # noqa: E402
from tests.fakes import GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode  # noqa: E402

node, clock = FakeNode(), FakeClock()
client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
parent = adapter.parent(reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID)))
kept, inner = {}, F.run_scenario


def run_scenario(*args, **kwargs):
    path = inner(*args, **kwargs)
    kept["audit"] = path["audit"]
    return path


F.run_scenario = run_scenario
start = time.perf_counter()
F.forecast(parent, scenario, horizons, step_k=step)
audit = kept["audit"]
record = dict(scenario=scenario, step_k=step, horizons=list(horizons), seconds=round(time.perf_counter() - start, 3),
              audit={k: audit.get(k) for k in ("epoch_calls", "real_epochs", "deferrals", "steps", "blocks",
                                               "unresolved_epoch_slots", "rejected_lots")})
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True)
print(json.dumps(record, sort_keys=True))
