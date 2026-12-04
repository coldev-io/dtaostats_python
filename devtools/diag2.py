import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.conftest import _build
from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import current_alpha_price
from dtaostats import shares as SH
data = json.load(open(sys.argv[1])); cs=_build(data["state"]); rec=data["recorded"]
emit=[s for s in cs.subnets.values() if s.eligible]
moving={s.netuid:(1<<64 if s.mechanism!=1 else (0 if s.moving_price<0 else s.moving_price<<32)) for s in emit}
burned={s.netuid:(s.miner_burned<<32) for s in emit}; enabled={s.netuid:s.enabled for s in emit}
be=block_emission_for_issuance(cs.total_issuance)
pre=SH.scale_by_miner_burn(SH.price_ema_shares(moving),burned)
bar=cs.gate_bar
if cs.block%360==0 or bar<=0: bar=SH.recompute_bar(pre,cs.bar_rank)
sh=SH.apply_gate(pre,bar,cs.gate_exp); tem=SH.subnet_block_emissions(sh,enabled,be)
nu=29; s=cs.subnets[nu]
price=current_alpha_price(s.mechanism,s.quote_weight,s.alpha_in,s.tao)>>32
for d in range(-3,4):
    v=((tem[nu]+d)<<32)//price>>32
    tag=" == REC" if v==rec[str(nu)]["alpha_in"] else ""
    print(f"tao_em{d:+d}={tem[nu]+d} -> alpha_in={v}{tag}")
print("my tao_em:", tem[nu], " share:", sh[nu], " below_bar(ratio>1):", bar>sh[nu])
