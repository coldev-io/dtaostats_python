import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc, load_state
from dtaostats.actors import Actors
from dtaostats import simulate

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 5
H = [int(x) for x in (sys.argv[2].split(",") if len(sys.argv) > 2 else ["360"])]
t0 = time.time()
cs = load_state.load(N)
tload = time.time() - t0
print(f"loaded block {N}: {len(cs.subnets)} subnets, {tload:.1f}s")
t0 = time.time()
base, out = simulate.forecast(cs, H, Actors())
tsim = time.time() - t0
maxh = max(H)
print(f"simulated {maxh} blocks in {tsim:.1f}s ({tsim/maxh*1000:.1f} ms/block)")
watch = [72, 64, 49, 4, 8]
for h in sorted(out):
    print(f"\n== horizon +{h} blocks (~{h*12/3600:.1f}h) ==")
    print("%-5s %-14s %-14s %-10s %-10s" % ("sn","alpha_out chg%","price","mv.price","yield(ann)%"))
    for nu in watch:
        if nu not in out[h]:
            continue
        b = base[nu]; a = out[h][nu]
        dao = (a["alpha_out"] - b["alpha_out"]) / b["alpha_out"] * 100 if b["alpha_out"] else 0
        ann = dao * (7200 * 365 / h)   # annualize the alpha-emission yield
        print("%-5d %-14.4f %-14.9f %-10.9f %-10.1f" % (nu, dao, a["spot"], a["moving"], ann))
