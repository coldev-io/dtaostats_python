# FF build: profile run_scenario on golden2. Usage: python3 -I -B ffprof.py <repo> <scenario> <blocks> <step_k|-> <out.txt>
import cProfile
import io
import pstats
import sys
import time

repo, scenario, blocks, step, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
sys.path.insert(0, repo)
from tests.test_closure import load_pair  # noqa: E402
from dtaostats.chain.capture import captured_inputs  # noqa: E402
from dtaostats.chain.forecast import run_scenario  # noqa: E402

p, _, addon, _ = load_pair("golden2")
parent = captured_inputs(p, addon)["parent"]
free = {int(n): v for n, v in addon["pot_free_rao"].items()}
kwargs = {} if step == "-" else {"step_k": int(step)}
prof = cProfile.Profile()
start = time.perf_counter()
prof.enable()
run_scenario(parent, scenario, (blocks,), pot_free=free, **kwargs)
prof.disable()
wall = time.perf_counter() - start
s = io.StringIO()
st = pstats.Stats(prof, stream=s)
st.sort_stats("tottime").print_stats(30)
st.sort_stats("cumulative").print_stats(40)
with open(out, "w") as f:
    f.write(f"scenario {scenario} blocks {blocks} step {step} wall_s {wall:.3f}\n")
    f.write(s.getvalue())
print(f"wall {wall:.3f}")
