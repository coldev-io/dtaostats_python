"""One block (or a step of k blocks) of `block_step`, in the chain's order.

spec 498: coinbase/block_step.rs:7 block_step
  1. TAO block emission, shared among subnets by their EMA prices      emission.py
  2. get_subnet_terms: alpha_in / tao_in / excess per subnet            emission.py
  3. chain buys and liquidity injection                                 coinbase.py
  4. alpha emission split into the pending payouts                      coinbase.py
  5. epochs that are due: payouts, root and miner sales, gamma          epoch.py, gamma.py
  6. moving prices from the post-coinbase spot                          prices.py
  7. extrinsics: only the actors (the TAO/USD oracle keeps feeding)

With k > 1 the amounts of k blocks are applied at once and the EMAs advance k blocks;
`verify` measures what that costs against k = 1.
"""

from dataclasses import dataclass

import numpy as np

from . import coinbase, emission, epoch, gamma, prices
from .state import floor32


@dataclass(frozen=True)
class Actors:
    """Who acts besides the chain. With all False the model is the chain alone (for verify)."""
    root_sell: bool = True        # root stakers claim their dividends and sell them
    miners_sell: bool = False     # miners unstake and sell their incentive
    oracle: bool = True           # the TAO/USD oracle keeps feeding the last price


CHAIN_ONLY = Actors(root_sell=False, miners_sell=False, oracle=False)


def block_step(st, block, actors, k=1):
    """Advance the state from block - k to `block`. Returns the block's recorded emission values."""
    emit = emission.emit_set(st)
    credit = float(emission.block_emission(st.total_issuance)) * k
    shares = emission.tao_shares(st, emit, block, k)
    tao_emission = floor32(credit * shares) if k == 1 else credit * shares
    sell_flag = emission.root_sell_flag(st, emit)
    tao_in, alpha_in, alpha_out, excess = emission.subnet_terms(st, tao_emission, emit, k)
    rec = coinbase.inject(st, emit, tao_in, alpha_in, excess)
    rec.update(coinbase.split(st, emit, alpha_out, sell_flag))
    rec["tao_emission"] = tao_emission
    st.acc["tao_emission"] += tao_emission

    held = np.maximum(st.held(), 1.0)
    st.acc["yield"] += rec["validators"] / held

    usd = gamma.usd_price(st.tao_usd, block)
    if actors.oracle and st.tao_usd:
        usd = st.tao_usd["feed"]
    if k == 1:
        ran = epoch.schedule(st, block)
    else:
        ran = epoch.schedule_window(st, block - k + 1, block)
    epoch.distribute(st, ran, actors, usd)
    rec["epochs"] = ran

    prices.update(st, block, st.spot(), k)
    st.block = block
    return rec
