import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.conftest import _build
from dtaostats.fixed import block_emission_for_issuance
from dtaostats.balancer import current_alpha_price
from dtaostats import shares as SH, terms as TT
from dtaostats.actors import Actors

data = json.load(open(sys.argv[1]))
cs = _build(data["state"]); recorded = data["recorded"]
emit = [s for s in cs.subnets.values() if s.eligible]
moving = {s.netuid: (1<<64 if s.mechanism!=1 else (0 if s.moving_price<0 else s.moving_price<<32)) for s in emit}
burned = {s.netuid: (s.miner_burned<<32) for s in emit}
enabled = {s.netuid: s.enabled for s in emit}
be = block_emission_for_issuance(cs.total_issuance)
pre = SH.scale_by_miner_burn(SH.price_ema_shares(moving), burned)
bar = cs.gate_bar
if cs.block % 360 == 0 or bar<=0: bar = SH.recompute_bar(pre, cs.bar_rank)
shares = SH.apply_gate(pre, bar, cs.gate_exp)
tao_em = SH.subnet_block_emissions(shares, enabled, be)
for s in emit:
    iss = s.alpha_issuance()
    ao = block_emission_for_issuance(iss)
    price = current_alpha_price(s.mechanism, s.quote_weight, s.alpha_in, s.tao)
    t = TT.subnet_terms(tao_em[s.netuid], ao, price, cs.root_tao, cs.tao_weight, iss)
    rec = recorded[str(s.netuid)]["alpha_in"]
    if t["alpha_in_rao"] != rec:
        price_u96 = price >> 32
        tem = tao_em[s.netuid]
        ain_bits = (tem<<32)//price_u96 if price_u96 else 0
        # implied tao_em range that yields recorded rec: rec = (X<<32)//price_u96 >> 32
        lo = ((rec<<32) * price_u96)>>32           # approx inverse
        print(f"sn{s.netuid}: mine={t['alpha_in_rao']} rec={rec} diff={t['alpha_in_rao']-rec} capped={t['excess_rao']>0}")
        print(f"   tao_em_u96={tem} (int={tem>>32}.frac={tem & 0xffffffff})  price_u96={price_u96}  reservoir_alpha={s.alpha_reservoir}")
        print(f"   alpha_in_i_bits={ain_bits} tou64={ain_bits>>32}")
        # what tao_em frac would flip it: try tem-1..tem+1
        for d in (-2,-1,1,2):
            v=((tem+d)<<32)//price_u96>>32
            if v==rec: print(f"   tao_em{d:+d} -> {v} == rec  (so my tao_em is {-d} ULP high)")
