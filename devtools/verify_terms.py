import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc
from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import current_alpha_price, PERQUINTILL
from dtaostats import shares as SH
from dtaostats import terms as TT

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 5
hN1 = rpc.block_hash(N - 1); hN = rpc.block_hash(N)
print(f"verify get_subnet_terms at block {N} (inputs {N-1})")

def i128le(hexv, signed):
    if hexv is None: return 0
    b = bytes.fromhex(hexv[2:])[:16]
    return int.from_bytes(b, "little", signed=signed)
def sv(pallet, item, at, n, signed=False):
    v = rpc.rpc("state_getStorage", ["0x"+rpc.prefix(pallet,item).hex(), at])
    if v is None: return None
    return int.from_bytes(bytes.fromhex(v[2:])[:n], "little", signed=signed)
def as_bool(hexv, default):
    return default if hexv is None else bytes.fromhex(hexv[2:])[:1] == b"\x01"
def swapbal(nu, at):
    key = rpc.prefix("Swap","SwapBalancer") + rpc.twox64(nu.to_bytes(2,"little")) + nu.to_bytes(2,"little")
    v = rpc.rpc("state_getStorage", ["0x"+key.hex(), at])
    return PERQUINTILL//2 if v is None else int.from_bytes(bytes.fromhex(v[2:])[:8],"little")

tao   = rpc.map_entries("SubtensorModule","SubnetTAO",hN1,4)
ain   = rpc.map_entries("SubtensorModule","SubnetAlphaIn",hN1,4)
aout  = rpc.map_entries("SubtensorModule","SubnetAlphaOut",hN1,4)
resv  = rpc.map_entries("Swap","BalancerAlphaReservoir",hN1,4)
mech  = rpc.map_entries("SubtensorModule","SubnetMechanism",hN1,4)
mp    = rpc.map_entries("SubtensorModule","SubnetMovingPrice",hN1,4)    # I96F32 signed
mb    = rpc.map_entries("SubtensorModule","MinerBurned",hN1,4)          # U96F32
en    = rpc.map_entries("SubtensorModule","SubnetEmissionEnabled",hN1,4)
first = rpc.map_entries("SubtensorModule","FirstEmissionBlockNumber",hN1,4)
subtok= rpc.map_entries("SubtensorModule","SubtokenEnabled",hN1,4)
regok = rpc.map_entries("SubtensorModule","NetworkRegistrationAllowed",hN1,4)
rec_tao = rpc.map_entries("SubtensorModule","SubnetTaoInEmission",hN,4)
rec_ain = rpc.map_entries("SubtensorModule","SubnetAlphaInEmission",hN,4)
rec_exc = rpc.map_entries("SubtensorModule","SubnetExcessTao",hN,4)

theta = sv("SubtensorModule","EmissionGateBar",hN1,16) or 0
h = sv("SubtensorModule","EmissionGateExponent",hN1,16) or (3 << 64)
rank = sv("SubtensorModule","EmissionBarRank",hN1,2) or 32
tao_weight = sv("SubtensorModule","TaoWeight",hN1,8) or 0
total_issuance = sv("SubtensorModule","TotalIssuance",hN1,8) or 0
root_tao = rpc.u64le(tao.get(0))
be_tao = block_emission_for_issuance(total_issuance)
print(f"block_emission(TAO)={be_tao}  theta={theta/2**64:.6f} h={h>>64} rank={rank} N%360={N%360}")

emit = [nu for nu in sorted(set(ain)|set(aout)) if nu and (nu in first)
        and as_bool(subtok.get(nu),False) and as_bool(regok.get(nu),True)]

def moving_price_u64f64(nu):
    m = rpc.u64le(mech.get(nu))
    if m != 1:
        return 1 << 64
    v = i128le(mp.get(nu), True)
    return 0 if v < 0 else (v << 32)

moving = {nu: moving_price_u64f64(nu) for nu in emit}
burned = {nu: (i128le(mb.get(nu), False) << 32) for nu in emit}   # U96F32 -> U64F64
enabled = {nu: as_bool(en.get(nu), True) for nu in emit}

shares = SH.get_shares(moving, burned, theta, h, N, rank)
tao_em = SH.subnet_block_emissions(shares, enabled, be_tao)

ok_tao=ok_ain=ok_exc=0; bad=[]; capped=0; absorbed_fail=0
for nu in emit:
    issuance = rpc.u64le(ain.get(nu)) + rpc.u64le(aout.get(nu)) + rpc.u64le(resv.get(nu))
    alpha_out = block_emission_for_issuance(issuance)
    price = current_alpha_price(1 if rpc.u64le(mech.get(nu))==1 else rpc.u64le(mech.get(nu)),
                                swapbal(nu,hN1), rpc.u64le(ain.get(nu)), rpc.u64le(tao.get(nu)))
    t = TT.subnet_terms(tao_em[nu], alpha_out, price, root_tao, tao_weight, issuance)
    rt = rpc.u64le(rec_tao.get(nu)); ra = rpc.u64le(rec_ain.get(nu)); re = rpc.u64le(rec_exc.get(nu))
    if t["excess_rao"] > 0: capped += 1
    dt = t["tao_in_rao"] - rt; da = t["alpha_in_rao"] - ra
    ok_tao += (dt == 0); ok_ain += (da == 0); ok_exc += (t["excess_rao"] == re)
    if dt != 0 or da != 0:
        bad.append((nu, t["tao_in_rao"], rt, dt, t["alpha_in_rao"], ra, da, t["excess_rao"], re))

n = len(emit)
print(f"emit subnets {n}")
print(f"  tao_in  exact {ok_tao}/{n}   alpha_in exact {ok_ain}/{n}   excess match {ok_exc}/{n}   (capped {capped})")
for row in bad[:15]:
    print("  sn%s tao sim=%d rec=%d d=%d | ain sim=%d rec=%d d=%d | exc sim=%d rec=%d" % row)
