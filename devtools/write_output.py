import sys, os, json, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc, load_state
from dtaostats.actors import Actors
from dtaostats import simulate_fast, output

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 50
H = [int(x) for x in (sys.argv[2].split(",") if len(sys.argv) > 2 else ["7200"])]  # demo: 1d only
cs = load_state.load(N)
t0 = time.time()
fb, fo = simulate_fast.forecast(cs, H, Actors())   # fast projection (mutates a FastState copy, not cs)
doc = output.build_document(cs, fb, fo, H, time.time())
dt = time.time() - t0
outdir = "C:/Users/Administrator/AppData/Local/Temp/claude/s/812846560341/scratchpad"
json.dump(doc, open(outdir + "/dtaostats.json", "w"))
open(outdir + "/dtaostats.csv", "w").write(output.to_csv(doc))
print(f"wrote dtaostats.json/.csv for block {doc['block']} in {dt:.1f}s ({len(doc)-4} subnets)")
print("sample sn72:", json.dumps(doc["sn72"], indent=0)[:600])
print("\nCSV head:")
print("\n".join(output.to_csv(doc).splitlines()[:1] + [l for l in output.to_csv(doc).splitlines() if l.startswith(("72,","64,","49,"))]))
