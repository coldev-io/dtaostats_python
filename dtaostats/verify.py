"""Reproduce the chain's recorded coinbase items from end-of-(N-1) state, to validate the engine
against any archive node. `python -m dtaostats verify --blocks N`."""
from __future__ import annotations
import copy
from .chain import Rpc, u64le, i128le
from .loader import load
from .actors import Actors
from . import simulate


def verify_block(rpc: Rpc, N: int):
    hN1 = rpc.block_hash(N - 1)
    hN = rpc.block_hash(N)
    cs = load(rpc, hN1, N)
    rec = {}
    simulate.step(cs, Actors(), record=rec)
    rt = rpc.map_entries("SubtensorModule", "SubnetTaoInEmission", hN)
    ra = rpc.map_entries("SubtensorModule", "SubnetAlphaInEmission", hN)
    re = rpc.map_entries("SubtensorModule", "SubnetExcessTao", hN)
    ro = rpc.map_entries("SubtensorModule", "SubnetAlphaOutEmission", hN)
    rm = rpc.map_entries("SubtensorModule", "SubnetMovingPrice", hN)
    ok = {"tao_in": 0, "alpha_in": 0, "excess": 0, "alpha_out": 0, "moving": 0}
    n = 0
    for nu, r in rec.items():
        n += 1
        ok["tao_in"] += (r["tao_in"] == u64le(rt.get(nu)))
        ok["alpha_in"] += (r["alpha_in"] == u64le(ra.get(nu)))
        ok["excess"] += (r["excess"] == u64le(re.get(nu)))
        ok["alpha_out"] += (r["alpha_out"] == u64le(ro.get(nu)))
        ok["moving"] += (cs.subnets[nu].moving_price == i128le(rm.get(nu), True))
    return n, ok
