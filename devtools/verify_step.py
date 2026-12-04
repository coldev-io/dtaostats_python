import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc, load_state
from dtaostats.actors import Actors
from dtaostats import simulate

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 5
cs = load_state.load(N - 1)                   # end-of-(N-1) state -> simulate block N
rec = {}
simulate.step(cs, Actors(), record=rec)
hN = rpc.block_hash(N)
rt = rpc.map_entries("SubtensorModule", "SubnetTaoInEmission", hN, 4)
ra = rpc.map_entries("SubtensorModule", "SubnetAlphaInEmission", hN, 4)
re = rpc.map_entries("SubtensorModule", "SubnetExcessTao", hN, 4)
ro = rpc.map_entries("SubtensorModule", "SubnetAlphaOutEmission", hN, 4)
rm = rpc.map_entries("SubtensorModule", "SubnetMovingPrice", hN, 4)
def i128(h): return 0 if h is None else int.from_bytes(bytes.fromhex(h[2:])[:16],"little",signed=True)
ok = {"tao_in":0,"alpha_in":0,"excess":0,"alpha_out":0,"moving":0}; n=0
for nu, r in rec.items():
    n += 1
    ok["tao_in"]   += (r["tao_in"]   == rpc.u64le(rt.get(nu)))
    ok["alpha_in"] += (r["alpha_in"] == rpc.u64le(ra.get(nu)))
    ok["excess"]   += (r["excess"]   == rpc.u64le(re.get(nu)))
    ok["alpha_out"]+= (r["alpha_out"]== rpc.u64le(ro.get(nu)))
    ok["moving"]   += (cs.subnets[nu].moving_price == i128(rm.get(nu)))
print(f"stateful step() vs chain at block {N}: {n} emit subnets")
for k,v in ok.items():
    print(f"  {k:10s} {v}/{n}")
