"""Per-block injection into the pools and the split of each subnet's alpha emission.

spec 498:
  inject     coinbase/run_coinbase.rs:94   inject_and_maybe_swap
             (chain buy with the excess TAO, then price-preserving liquidity; pallets/swap impls.rs:99)
  split      coinbase/run_coinbase.rs:313  emit_to_subnets, step 3
             (burn, recycle, owner, validator minus root, miner, gamma; root alpha queued or recycled)
"""

import numpy as np

from . import pool
from .emission import root_proportion
from .state import BURN, MINER, OWNER, RECYCLE, V0, VALIDATOR, floor32


def inject(st, emit, tao_in, alpha_in, excess):
    """Chain buy and liquidity injection for every subnet in `emit`. Returns what the chain
    records for the block: SubnetTaoInEmission, SubnetAlphaInEmission, SubnetExcessTao."""
    tao_inj = np.floor(tao_in)
    alpha_inj = np.floor(alpha_in)
    to_swap = np.floor(excess)

    # 1. Chain buy: the excess TAO buys alpha for the protocol, fee-free, at any price
    #    (swap_tao_for_alpha with max price and drop_fees, :120-141). Pools never swapped
    #    before are first reset to equal weights (maybe_initialize_palswap, impls.rs:39).
    buying = emit & (to_swap > 0)
    fresh = buying & st.dynamic & ~st.initialized
    st.q = np.where(fresh, 0.5, st.q)
    st.initialized |= fresh
    paid, got = pool.buy(st.q, st.tao, st.alpha_in, np.where(buying & st.dynamic, to_swap, 0.0))
    paid = np.where(buying & ~st.dynamic, to_swap, paid)          # non-dynamic subnets swap 1:1
    got = np.where(buying & ~st.dynamic, to_swap, got)
    st.alpha_in -= got
    st.tao += paid
    st.alpha_out += got
    st.protocol += got
    st.acc["chain_buy_tao"] += paid
    st.acc["chain_buy_alpha"] += got

    # 2. Liquidity: TAO and alpha join the pool at the current price; the balancer weight
    #    moves instead. What would push a weight outside [0.01, 0.99] waits in a reservoir.
    q, t_join, a_join, t_res, a_res = pool.add_liquidity(st.q, st.tao, st.alpha_in, st.tao_res,
                                                         st.alpha_res, tao_inj, alpha_inj)
    st.q = np.where(emit, q, st.q)
    t_join = np.where(emit, t_join, 0.0)
    a_join = np.where(emit, a_join, 0.0)
    st.tao_res = np.where(emit, t_res, st.tao_res)
    st.alpha_res = np.where(emit, a_res, st.alpha_res)
    st.tao += t_join
    st.alpha_in += a_join
    st.acc["alpha_injected"] += a_join

    # TAO actually moved into subnets is the block's new issuance; the rest of the
    # block's credit is recycled (run_coinbase.rs:225, coinbase/tao.rs:303).
    st.total_issuance += float(paid.sum() + np.where(emit, tao_inj, 0.0).sum())
    return {"tao_in_emission": t_join, "alpha_in_emission": a_join, "excess_tao": paid}


def split(st, emit, alpha_out, sell_flag):
    """Mint each subnet's alpha emission and divide it among the slots of
    SubnetEmissionWeights [burn, recycle, owner, validator, miner] and the gamma shares.
    Root is paid off the top of the validator slot: min(V0 x root proportion, validator slot)."""
    ao = np.where(emit, alpha_out, 0.0)
    st.alpha_out += np.floor(ao)

    burn = np.floor(ao * st.w[:, BURN])               # burned: stays counted in SubnetAlphaOut
    recycle = np.floor(ao * st.w[:, RECYCLE])         # recycled: leaves SubnetAlphaOut and issuance
    st.acc["burned"] += burn
    st.alpha_out -= recycle
    st.acc["recycled"] += recycle
    st.pend["O"] += np.floor(ao * st.w[:, OWNER])

    validator_slot = floor32(ao * st.w[:, VALIDATOR])
    share = np.minimum(floor32(root_proportion(st, st.issuance()) * V0), st.w[:, VALIDATOR])
    root_alpha = np.minimum(floor32(ao * share), validator_slot)
    validators = validator_slot - root_alpha
    st.pend["S"] += np.floor(ao * st.w[:, MINER])
    st.pend["G"] += np.where(st.gamma_frac > 0, np.floor(ao * st.gamma_frac), 0.0)
    st.pend["V"] += np.floor(validators)
    st.acc["validator_alpha"] += np.floor(validators)
    if sell_flag:
        st.pend["R"] += np.floor(root_alpha)
    else:
        st.alpha_out -= np.floor(root_alpha)
        st.acc["recycled"] += np.floor(root_alpha)
    return {"alpha_out_emission": np.floor(ao), "validators": validators}
