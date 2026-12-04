import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.conftest import _build
from dtaostats.balancer import current_alpha_price, calculate_price, PERQUINTILL
data=json.load(open(sys.argv[1])); cs=_build(data["state"]); rec=data["recorded"]
s=cs.subnets[29]
price_u64f64 = current_alpha_price(s.mechanism, s.quote_weight, s.alpha_in, s.tao)
price_u96 = price_u64f64 >> 32
tem = 433401131048128
print("price_u64f64=",price_u64f64," price_u96=",price_u96)
print("real tao_em/price =", tem/price_u96)
print("U96F32 div floor(tem*2^32/price)>>32 =", ((tem<<32)//price_u96)>>32)
print("single floor(tem/price) =", tem//price_u96)
for d in range(-2,3):
    p=price_u96+d
    v=((tem<<32)//p)>>32
    print(f"  price_u96{d:+d}={p} -> alpha_in={v}{' ==REC' if v==rec['29']['alpha_in'] else ''}")
# is the chain maybe using single-floor (tem//price)? 
print("REC=",rec['29']['alpha_in'])
# check: does saturating_from_num(U64F64 price) to U96F32 round or truncate? try rounding price_u96
pr_round = (price_u64f64 + (1<<31)) >> 32
print("price_u96 trunc=",price_u96," round=",pr_round," -> alpha_in(round)=",((tem<<32)//pr_round)>>32)
