import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc
from dtaostats.balancer import current_alpha_price

N = 9647399   # dtaostats sample block
h = rpc.block_hash(N)

def val(pallet, item, at):
    k = "0x" + rpc.prefix(pallet, item).hex()
    return rpc.rpc("state_getStorage", [k, at])

# gate params (StorageValue)
def sv_u64f64(pallet,item,at):
    v = rpc.rpc("state_getStorage",["0x"+rpc.prefix(pallet,item).hex(), at])
    if v is None: return None
    return int.from_bytes(bytes.fromhex(v[2:])[:16],"little")
def sv_u16(pallet,item,at):
    v = rpc.rpc("state_getStorage",["0x"+rpc.prefix(pallet,item).hex(), at])
    if v is None: return None
    return int.from_bytes(bytes.fromhex(v[2:])[:2],"little")
bar = sv_u64f64("SubtensorModule","EmissionGateBar",h)
exp = sv_u64f64("SubtensorModule","EmissionGateExponent",h)
rank = sv_u16("SubtensorModule","EmissionBarRank",h)
print("EmissionGateBar =", bar, "(U64F64 ->", (bar/2**64 if bar else None), ")")
print("EmissionGateExponent =", exp, "(->", (exp/2**64 if exp else None), ")")
print("EmissionBarRank =", rank)

# SwapBalancer (Twox64Concat NetUid under Swap) for a few subnets; reserves SubnetTAO/SubnetAlphaIn
tao = rpc.map_entries("SubtensorModule","SubnetTAO",h,4)
ain = rpc.map_entries("SubtensorModule","SubnetAlphaIn",h,4)
mech = rpc.map_entries("SubtensorModule","SubnetMechanism",h,4)
def swapbal(nu, at):
    pfx = rpc.prefix("Swap","SwapBalancer")
    key = pfx + rpc.twox64(nu.to_bytes(2,"little")) + nu.to_bytes(2,"little")
    v = rpc.rpc("state_getStorage",["0x"+key.hex(), at])
    if v is None: return PERQUINTILL//2
    return int.from_bytes(bytes.fromhex(v[2:])[:8],"little")
from dtaostats.balancer import PERQUINTILL
dt = json.load(open("E:/workspace/bittensor/subnets/72-coldev/research/dtaostats_io_9647399.json"))
print("\n%-6s %-16s %-16s %-10s %-16s %-16s %-8s" % ("sn","spot(ours)","dtao tr.price","rel%","alpha_res","tao_res","qweight"))
for nu in [72,49,64,16,4,86]:
    q = swapbal(nu,h); ar = rpc.u64le(ain.get(nu)); tr = rpc.u64le(tao.get(nu)); mc = rpc.u64le(mech.get(nu))
    sp_bits = current_alpha_price(1 if mc==1 else mc, q, ar, tr)
    sp = sp_bits/2**64
    d = dt.get(f"sn{nu}",{}).get("trading_price")
    rel = (sp-d)/d*100 if d else float('nan')
    print("%-6s %-16.9f %-16.9f %-10.5f %-16d %-16d %-8d" % (nu, sp, d or 0, rel, ar, tr, q))
