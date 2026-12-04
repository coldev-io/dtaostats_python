"""Capture a block's loaded input state + the chain's recorded coinbase outputs into a JSON fixture,
so tests/ can verify the engine offline (no node). Usage: python devtools/capture_fixture.py N"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dataclasses import asdict
from devtools import rpc as devrpc
from dtaostats.chain import Rpc, u64le, i128le
from dtaostats.loader import load

N = int(sys.argv[1]) if len(sys.argv) > 1 else devrpc.head_block() - 50
rpc = Rpc()
hN1 = rpc.block_hash(N - 1); hN = rpc.block_hash(N)
cs = load(rpc, hN1, N)
state = {"block": cs.block, "total_issuance": cs.total_issuance, "tao_weight": cs.tao_weight,
         "gate_bar": cs.gate_bar, "gate_exp": cs.gate_exp, "bar_rank": cs.bar_rank,
         "moving_alpha": cs.moving_alpha, "root_tao": cs.root_tao, "subnets": {}}
for nu, s in cs.subnets.items():
    d = asdict(s); d["emission_weights"] = list(d["emission_weights"]); state["subnets"][str(nu)] = d
rt = rpc.map_entries("SubtensorModule", "SubnetTaoInEmission", hN)
ra = rpc.map_entries("SubtensorModule", "SubnetAlphaInEmission", hN)
re = rpc.map_entries("SubtensorModule", "SubnetExcessTao", hN)
ro = rpc.map_entries("SubtensorModule", "SubnetAlphaOutEmission", hN)
rm = rpc.map_entries("SubtensorModule", "SubnetMovingPrice", hN)
recorded = {}
for nu in cs.subnets:
    recorded[str(nu)] = {"tao_in": u64le(rt.get(nu)), "alpha_in": u64le(ra.get(nu)),
                         "excess": u64le(re.get(nu)), "alpha_out": u64le(ro.get(nu)),
                         "moving": i128le(rm.get(nu), True)}
out = {"N": N, "state": state, "recorded": recorded}
path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures", f"block_{N}.json")
json.dump(out, open(path, "w"))
print("wrote", path, os.path.getsize(path), "bytes,", len(cs.subnets), "subnets")
