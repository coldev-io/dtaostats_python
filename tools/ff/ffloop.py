# FF build: the loop's forecast on golden block 2 as the loop builds it: adapter.parent() of the run's snapshot read
# from the recorded node (tests/fakes.py, as tests/test_sim_adapter.py does), which carries SubnetEpochConsensus
# (Null on 7 subnets). Runs forecast.forecast(parent, scenario, horizons, checkpoint, step_k) and writes each horizon's
# cells as reached, in p2ref.py's format (horizons -> {netuid: cells}), so ffcmp.py reads it.
# Usage: python3 -I -B ffloop.py <repo> <scenario> <horizons, comma> <out.json> <step_k>
import json
import os
import sys
import time

repo, scenario, horizons, out = sys.argv[1], sys.argv[2], tuple(int(h) for h in sys.argv[3].split(",")), sys.argv[4]
step = int(sys.argv[5])
sys.path.insert(0, repo)
from dtaostats import reads  # noqa: E402
from dtaostats.chain.forecast import forecast  # noqa: E402
from dtaostats.forecast import adapter  # noqa: E402
from dtaostats.rpc import Client  # noqa: E402
from tests.fakes import GOLDEN_SPACING, SELFCHECK_NETUID, FakeClock, FakeNode  # noqa: E402

node, clock = FakeNode(), FakeClock()
client = Client("http://node.invalid", spacing=GOLDEN_SPACING, post=node, clock=clock, sleep=clock.sleep)
parent = adapter.parent(reads.snapshot(reads.fetch(client, node.head, (), SELFCHECK_NETUID)))
nulls = sorted(int(n) for n, r in parent["subnets"].items() if r.get("SubtensorModule.SubnetEpochConsensus") == "Null")
start = time.perf_counter()
done = {"block": parent["number"], "scenario": scenario, "step_k": step, "cpu": len(os.sched_getaffinity(0)),
        "parent": "adapter.parent(golden block 2 recorded reads)", "null_consensus": nulls, "horizons": {},
        "seconds": {}}


def write():
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        json.dump(done, f, sort_keys=True, allow_nan=False)
    os.replace(tmp, out)


def reached(horizon, cells, root_sell):
    done["horizons"][str(horizon)] = {str(n): c for n, c in cells.items()}
    done["seconds"][str(horizon)] = round(time.perf_counter() - start, 3)
    write()
    print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {scenario} k={step} horizon {horizon} at "
          f"{done['seconds'][str(horizon)]} s", flush=True)


forecast(parent, scenario, horizons, checkpoint=reached, step_k=step)
done["total_seconds"] = round(time.perf_counter() - start, 3)
write()
print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {scenario} k={step} DONE {done['total_seconds']} s", flush=True)
