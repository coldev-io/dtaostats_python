import sys, os, json, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.conftest import _build
from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import current_alpha_price
from dtaostats import shares as SH, transcendental as TR
data=json.load(open(sys.argv[1])); cs=_build(data["state"]); rec=data["recorded"]
emit=[s for s in cs.subnets.values() if s.eligible]
moving={s.netuid:(1<<64 if s.mechanism!=1 else (0 if s.moving_price<0 else s.moving_price<<32)) for s in emit}
burned={s.netuid:(s.miner_burned<<32) for s in emit}; enabled={s.netuid:s.enabled for s in emit}
be=block_emission_for_issuance(cs.total_issuance)
pre=SH.scale_by_miner_burn(SH.price_ema_shares(moving),burned)
bar=cs.gate_bar
if cs.block%360==0 or bar<=0: bar=SH.recompute_bar(pre,cs.bar_rank)
# share BEFORE gate for sn29
pre29=pre[29]; theta=bar; h=cs.gate_exp
ratio = (theta<<64)//pre29
print("sn29 pre-gate share:", pre29, " theta:", theta, " ratio=theta/share bits:", ratio, " real:", ratio/2**64)
sp = TR.safe_pow(ratio, h)
print("my safe_pow(ratio,3) bits:", sp, " real:", sp/2**64, " exact ratio^3:", (ratio/2**64)**3)
gate_my = (1<<64)//((1<<64)+sp)
print("my gate:", gate_my/2**64, " exact gate:", 1/(1+(ratio/2**64)**3))
# trace safe_pow internals
val_i = ratio >> 32
vln = TR.ln(val_i)
print("val_i(I32F32):", val_i, val_i/2**32, " ln bits:", vln, " real ln:", vln/2**32 if vln else None, " math.ln:", math.log(ratio/2**64))
p_i = h>>32
prod = TR._ckmul(p_i, vln)
print("p_i:", p_i, " prod:", prod, prod/2**32, " exp(prod) bits:", TR.exp(prod), " real exp:", math.exp(prod/2**32))
