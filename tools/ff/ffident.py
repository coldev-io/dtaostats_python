# FF build: byte identity of run_scenario's k = 1 output. Runs one scenario on golden2 from <repo> and writes the
# sha256 and length of json.dumps(result, sort_keys=True, allow_nan=False).
# Usage: python3 -I -B ffident.py <repo> <scenario> <blocks> <mode: plain|k1> <out.json>
#   plain = run_scenario(...) with no step_k argument (works on the old code too); k1 = run_scenario(..., step_k=1).
import hashlib
import json
import sys
import time

repo, scenario, blocks, mode, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
sys.path.insert(0, repo)
from tests.test_closure import load_pair  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.chain.forecast import run_scenario  # noqa: E402
import dtaostats.chain.forecast as module  # noqa: E402

p, _, addon, _ = load_pair("golden2")
parent = captured_inputs(p, addon)["parent"]
free = {int(n): v for n, v in addon["pot_free_rao"].items()}
kwargs = {"step_k": 1} if mode == "k1" else {}
start = time.perf_counter()
result = run_scenario(parent, scenario, (blocks,), pot_free=free, **kwargs)
body = json.dumps(result, sort_keys=True, allow_nan=False).encode()
record = dict(repo=repo, module=module.__file__, scenario=scenario, blocks=blocks, mode=mode,
              sha256=hashlib.sha256(body).hexdigest(), bytes=len(body), seconds=round(time.perf_counter() - start, 3))
with open(out, "w") as f:
    json.dump(record, f, sort_keys=True)
print(json.dumps(record, sort_keys=True))
