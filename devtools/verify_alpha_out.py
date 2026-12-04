import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc
from dtaostats.fixed import block_emission_for_issuance

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 5
hN1 = rpc.block_hash(N - 1)
hN  = rpc.block_hash(N)
print(f"verify SubnetAlphaOutEmission at block {N}: inputs from {N-1}")

ain  = rpc.map_entries("SubtensorModule", "SubnetAlphaIn", hN1, 4)
aout = rpc.map_entries("SubtensorModule", "SubnetAlphaOut", hN1, 4)
resv = rpc.map_entries("Swap", "BalancerAlphaReservoir", hN1, 4)
# eligibility inputs (get_subnets_to_emit_to)
first = rpc.map_entries("SubtensorModule", "FirstEmissionBlockNumber", hN1, 4)   # OptionQuery -> present key only
subtok = rpc.map_entries("SubtensorModule", "SubtokenEnabled", hN1, 4)           # bool, DefaultFalse
regok = rpc.map_entries("SubtensorModule", "NetworkRegistrationAllowed", hN1, 4) # bool, DefaultRegistrationAllowed(True)
recorded = rpc.map_entries("SubtensorModule", "SubnetAlphaOutEmission", hN, 4)

def as_bool(hexv, default):
    if hexv is None:
        return default
    return bytes.fromhex(hexv[2:])[:1] == b"\x01"

netuids = sorted(set(ain) | set(aout))
exact = 0; mism = []; skipped = 0
for nu in netuids:
    if nu == 0:
        continue
    eligible = (nu in first) and as_bool(subtok.get(nu), False) and as_bool(regok.get(nu), True)
    rec = rpc.u64le(recorded.get(nu))
    if not eligible:
        skipped += 1
        if rec != 0:
            mism.append((nu, "ELIG", 0, rec, 0))
        continue
    issuance = rpc.u64le(ain.get(nu)) + rpc.u64le(aout.get(nu)) + rpc.u64le(resv.get(nu))
    sim = block_emission_for_issuance(issuance)
    if sim == rec:
        exact += 1
    else:
        mism.append((nu, sim, rec, sim - rec, issuance))

print(f"subnets {len([n for n in netuids if n])}  eligible-exact {exact}  skipped(ineligible) {skipped}  mismatch {len(mism)}")
for row in mism[:20]:
    print("  sn%s: sim=%s rec=%s diff=%s issuance=%s" % row)
