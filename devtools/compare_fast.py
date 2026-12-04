import sys, os, time, copy
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc, load_state
from dtaostats.actors import Actors
from dtaostats import simulate, simulate_fast

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 50
H = int(sys.argv[2]) if len(sys.argv) > 2 else 360
cs = load_state.load(N)
cs2 = copy.deepcopy(cs)
# fast
t0 = time.time(); fb, fo = simulate_fast.forecast(cs, [H], Actors()); tfast = time.time() - t0
# exact
t0 = time.time(); eb, eo = simulate.forecast(cs2, [H], Actors()); texact = time.time() - t0
print(f"H={H}: fast {tfast:.2f}s ({tfast/H*1e6:.0f} us/blk)  exact {texact:.1f}s ({texact/H*1000:.1f} ms/blk)  speedup {texact/tfast:.0f}x")
watch = [72, 64, 49, 4, 8, 29]
print("%-5s %-16s %-16s %-10s | %-16s %-10s" % ("sn","alpha_out fast","alpha_out exact","rel","spot fast","spot rel"))
for nu in watch:
    if nu not in fo[H] or nu not in eo[H]: continue
    af = fo[H][nu]["alpha_out"]; ae = eo[H][nu]["alpha_out"]
    sf = fo[H][nu]["spot"]; se = eo[H][nu]["spot"]
    rel = (af-ae)/ae if ae else 0; srel = (sf-se)/se if se else 0
    print("%-5d %-16.1f %-16d %-10.2e | %-16.9f %-10.2e" % (nu, af, ae, rel, sf, srel))
