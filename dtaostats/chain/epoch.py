"""Epochs: when each subnet's pending emission is paid out, and where it goes.

spec 498: coinbase/run_coinbase.rs:417 epoch_schedule_for_block, :458 drain_pending,
          :553 distribute_emissions_to_subnets, :1022 distribute_emission, :1283 should_run_epoch;
          staking/deferred_dividends.rs:167, staking/basket_flush.rs:370, staking/claim_root.rs.

The epoch itself (Yuma consensus over weights and bonds) is not re-run: validators keep their
weights, so each epoch pays out as the last one did. What matters for the pools is where the
alpha ends up:

  owner cut, validator dividends   -> stake (held)
  miner incentive                  -> stake, except the MinerBurned share (burned or recycled);
                                      sold in the 'miners sell' scenario
  root dividends                   -> the validator's take is stake; the rest goes to the root
                                      baskets and is sold when root stakers claim (claim_root);
                                      the main scenario sells it as it is paid
  gamma shares                     -> sold for the target subnets' alpha (gamma.py)
"""

import numpy as np

from . import gamma, pool

ROOT_TAKE = 11_796 / 65_535      # default validator take (runtime/src/lib.rs:1027), kept as stake


def due(st, block):
    """should_run_epoch (run_coinbase.rs:1290)."""
    return (st.tempo > 0) & (((st.pending_epoch_at > 0) & (block >= st.pending_epoch_at))
                             | (st.bsls > st.tempo) | (block - st.last_epoch >= st.tempo))


def schedule(st, block):
    """drain_pending's slots for one block: at most MaxEpochsPerBlock epochs, only one when a
    Null-consensus subnet is due (it goes first); the others are deferred by a block, which
    shifts their phase for good. Returns the subnets (indices) whose epoch runs."""
    st.bsls = np.minimum(st.bsls + 1, st.tempo + 1)
    order = list(np.nonzero(due(st, block))[0])          # NetworksAdded order: ascending netuid
    cap = st.max_epochs
    nulls = [i for i in order if st.null[i]]
    if nulls:
        order = [nulls[0]] + [i for i in order if i != nulls[0]]
        cap = min(cap, 1)
    run, deferred = order[:cap], order[cap:]
    st.pending_epoch_at[deferred] = block + 1
    st.bsls[run] = 0
    st.last_epoch[run] = block
    st.pending_epoch_at[run] = 0
    return sorted(run)


def schedule_window(st, first, last):
    """Epochs due in blocks first..last (a multi-block forecast step), without the per-block cap."""
    nxt = np.where(st.pending_epoch_at > 0, st.pending_epoch_at,
                   np.where(st.bsls > st.tempo, first, st.last_epoch + st.tempo))
    nxt = np.maximum(nxt, first)
    run = (st.tempo > 0) & (nxt <= last)
    st.last_epoch = np.where(run, nxt, st.last_epoch)
    st.pending_epoch_at = np.where(run, 0.0, st.pending_epoch_at)
    st.bsls = np.where(run, last - nxt, np.minimum(st.bsls + (last - first + 1), st.tempo + 1))
    return list(np.nonzero(run)[0])


def distribute(st, ran, actors, usd):
    """Pay out the pending emission of the subnets in `ran` (distribute_emission, then
    mint_gamma_emission for gamma sources, in ascending netuid order)."""
    if not len(ran):
        return
    mask = np.zeros(len(st.netuids), dtype=bool)
    mask[ran] = True
    S, V, R, O = (np.where(mask, st.pend[k], 0.0) for k in "SVRO")
    for k in "SVRO":
        st.pend[k] = np.where(mask, 0.0, st.pend[k])

    withheld = np.floor(S * np.minimum(st.miner_burned, 1.0))     # owner-coldkey UIDs
    recycled = np.where(st.recycles_burn, withheld, 0.0)
    st.alpha_out -= recycled
    st.acc["recycled"] += recycled
    st.acc["burned"] += withheld - recycled
    miners = S - withheld
    take = np.floor(ROOT_TAKE * R)
    baskets = R - take
    st.staked += miners + V + O + take + baskets

    if actors.root_sell:
        _sell(st, baskets, "root")
    if actors.miners_sell:
        _sell(st, miners, "miner")

    for i in sorted(i for i in ran if i in st.gamma_splits):
        gamma.allot(st, i)
        gamma.convert(st, i, usd)


def _sell(st, alpha, who):
    """Unstake and sell alpha into each subnet's pool. Fee-free for root claims; for miners the
    fee alpha is re-sold fee-free for the block author, so the pool sees the same sale."""
    paid, got = pool.sell(st.q, st.tao, st.alpha_in, np.where(st.dynamic, alpha, 0.0))
    paid = np.where(st.dynamic, paid, alpha)
    got = np.where(st.dynamic, got, alpha)
    st.staked -= paid
    st.alpha_in += paid
    st.alpha_out -= paid
    st.tao -= got
    st.acc[who + "_sold_alpha"] += paid
    st.acc[who + "_sold_tao"] += got
    if who == "root":
        st.root_tao += float(got.sum())     # claimed TAO is restaked on root (claim_root.rs:946-958)
