import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from devtools import rpc
from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import current_alpha_price, calculate_price, adjust_protocol_liquidity, buy_alpha_for_tao, PERQUINTILL
from dtaostats import shares as SH, terms as TT
from dtaostats.moving import new_moving_price

N = int(sys.argv[1]) if len(sys.argv) > 1 else rpc.head_block() - 5
hN1 = rpc.block_hash(N - 1); hN = rpc.block_hash(N)
print(f"verify SubnetMovingPrice at block {N} (inputs {N-1})")

def i128le(h, signed):
    return 0 if h is None else int.from_bytes(bytes.fromhex(h[2:])[:16], "little", signed=signed)
def sv(p, it, at, n, signed=False):
    v = rpc.rpc("state_getStorage", ["0x"+rpc.prefix(p,it).hex(), at])
    return None if v is None else int.from_bytes(bytes.fromhex(v[2:])[:n], "little", signed=signed)
def ab(h, d): return d if h is None else bytes.fromhex(h[2:])[:1] == b"\x01"

tao=rpc.map_entries("SubtensorModule","SubnetTAO",hN1,4); ain=rpc.map_entries("SubtensorModule","SubnetAlphaIn",hN1,4)
aout=rpc.map_entries("SubtensorModule","SubnetAlphaOut",hN1,4); resv=rpc.map_entries("Swap","BalancerAlphaReservoir",hN1,4)
mech=rpc.map_entries("SubtensorModule","SubnetMechanism",hN1,4); mp=rpc.map_entries("SubtensorModule","SubnetMovingPrice",hN1,4)
mb=rpc.map_entries("SubtensorModule","MinerBurned",hN1,4); en=rpc.map_entries("SubtensorModule","SubnetEmissionEnabled",hN1,4)
first=rpc.map_entries("SubtensorModule","FirstEmissionBlockNumber",hN1,4); subtok=rpc.map_entries("SubtensorModule","SubtokenEnabled",hN1,4)
regok=rpc.map_entries("SubtensorModule","NetworkRegistrationAllowed",hN1,4); halv=rpc.map_entries("SubtensorModule","EMAPriceHalvingBlocks",hN1,4)
rec_mp=rpc.map_entries("SubtensorModule","SubnetMovingPrice",hN,4)
sbal=rpc.swap_map_entries("SwapBalancer",hN1,8); tresv=rpc.swap_map_entries("BalancerTaoReservoir",hN1,8); aresv=rpc.swap_map_entries("BalancerAlphaReservoir",hN1,8)

theta=sv("SubtensorModule","EmissionGateBar",hN1,16) or 0; h=sv("SubtensorModule","EmissionGateExponent",hN1,16) or (3<<64)
rank=sv("SubtensorModule","EmissionBarRank",hN1,2) or 32; tao_weight=sv("SubtensorModule","TaoWeight",hN1,8) or 0
total_issuance=sv("SubtensorModule","TotalIssuance",hN1,8) or 0; moving_alpha=sv("SubtensorModule","SubnetMovingAlpha",hN1,16,signed=True)
if moving_alpha is None: moving_alpha=12885
root_tao=rpc.u64le(tao.get(0)); be_tao=block_emission_for_issuance(total_issuance)

emit=[nu for nu in sorted(set(ain)|set(aout)) if nu and (nu in first) and ab(subtok.get(nu),False) and ab(regok.get(nu),True)]
def mpu(nu):
    if rpc.u64le(mech.get(nu))!=1: return 1<<64
    v=i128le(mp.get(nu),True); return 0 if v<0 else (v<<32)
moving={nu:mpu(nu) for nu in emit}; burned={nu:(i128le(mb.get(nu),False)<<32) for nu in emit}; enabled={nu:ab(en.get(nu),True) for nu in emit}
shares=SH.get_shares(moving,burned,theta,h,N,rank); tao_em=SH.subnet_block_emissions(shares,enabled,be_tao)

oku=badu=capped=0; bad=[]
for nu in emit:
    if rpc.u64le(mech.get(nu))!=1: continue
    issuance=rpc.u64le(ain.get(nu))+rpc.u64le(aout.get(nu))+rpc.u64le(resv.get(nu))
    alpha_out=block_emission_for_issuance(issuance)
    q0=sbal.get(nu) or PERQUINTILL//2
    ar0=rpc.u64le(ain.get(nu)); tr0=rpc.u64le(tao.get(nu))
    price=calculate_price(q0,ar0,tr0)
    t=TT.subnet_terms(tao_em[nu],alpha_out,price,root_tao,tao_weight,issuance)
    tao_resv0=tresv.get(nu,0); alpha_resv0=aresv.get(nu,0)
    if t["excess_rao"]>0:
        capped+=1
        bought=buy_alpha_for_tao(q0,ar0,tr0,t["excess_rao"])
        arb=ar0-bought; trb=tr0+t["excess_rao"]   # post buy-swap reserves
    else:
        arb=ar0; trb=tr0
    pa_tao,pa_alpha,newq,_,_=adjust_protocol_liquidity(q0,arb,trb,tao_resv0,alpha_resv0,t["tao_in_rao"],t["alpha_in_rao"])
    ar1=arb+pa_alpha; tr1=trb+pa_tao
    spot_new=current_alpha_price(1,newq,ar1,tr1)
    feb=first.get(nu)
    first_emission=int.from_bytes(bytes.fromhex(feb[2:])[:8],"little") if feb else N
    halving=rpc.u64le(halv.get(nu)) or 201600
    sim_mp=new_moving_price(N,first_emission,halving,moving_alpha,i128le(mp.get(nu),True),spot_new)
    rec=i128le(rec_mp.get(nu),True)
    if sim_mp==rec: oku+=1
    else: badu+=1; bad.append((nu,sim_mp,rec,sim_mp-rec))

print(f"moving_alpha(I96F32)={moving_alpha}  emit mech1 subnets: exact {oku}  mismatch {badu}  (of which capped w/ buy-swap {capped})")
for nu,s,r,d in bad[:15]:
    print(f"  sn{nu}: sim={s} rec={r} diff={d} (rel {d/r if r else 0:.2e})")
