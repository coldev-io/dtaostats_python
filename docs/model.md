# The model

A projection answers one question: if nobody traded from now on, what would
the chain do to each subnet over the next N blocks? The answer is computed
by replaying `block_step` of pallet-subtensor block by block, on subnet
totals. It was written against runtime spec 498 (`node-subtensor`, tag
`v498`) and is tested against the chain at every block the service
processes.

## State

One batched `state_queryStorageAt` reads everything: 17 plain values and
40 items per subnet (`dtaostats/storage.py` is the full list). Amounts stay
in rao and fixed-point numbers keep their bit patterns until they are used.
The subnets are listed once; after that each read carries the chain's
subnet count and every known subnet's flag, which shows when the set has
changed.

The simulation holds this state in float64 arrays of shape (scenarios,
subnets). The chain computes in fixed point. Where its truncation is large
enough to matter the truncation is reproduced: the pool price, the root
proportion and the moving price are cut to 32 fractional bits, amounts to
whole rao.

## One block

`Simulation._step` follows `block_step`. The right-hand column names the
runtime function each part mirrors.

| Step | Runtime | What happens |
|---|---|---|
| TAO emission | `get_block_emission_for_issuance` | 1 TAO per block, halved at each midpoint of the remaining supply (0.5 today). |
| Shares | `get_shares` | Each emitting subnet's moving price times the part of its miner emission that is paid out (`1 - MinerBurned`). |
| Emission gate | `get_subnet_block_emissions`, `maybe_update_emission_gate_bar` | `share / (1 + (bar/share)^h)`, renormalised. The bar is the share at rank `EmissionBarRank` (48 today, `h` = 3) and is recomputed every 360 blocks. Emission-disabled subnets get nothing. The chain takes the power in I32F32 and uses the largest such number where that fails; see below. |
| Injection | `get_subnet_terms` | TAO goes into the pool with `tao / price` alpha, but no more alpha than `root proportion x alpha emission`. If that cap binds, only the TAO matching the capped alpha is injected. |
| Chain buy | `inject_and_maybe_swap` | The TAO left over buys alpha from the pool, without fees. The alpha becomes protocol-owned (`SubnetProtocolAlpha`). A buy the pool cannot serve is refunded. |
| Liquidity | `adjust_protocol_liquidity` | The injected TAO and alpha shift the pool weights so that the price does not move. Near a weight bound the liquidity waits in the reservoirs. |
| Alpha out | `emit_to_subnets`, step 3 | The alpha emission (1 per block, with its own halving) is split by the subnet's emission weights into burn, recycle, owner, validator and miner parts, plus its gamma shares. |
| Root share | `get_root_emission_share` | Root stakers are paid out of the validator part: the default validator share times the root proportion, at most the whole validator part. While the moving prices of the emitting subnets sum to 1 or less, this alpha is recycled instead. |
| Epochs | `drain_pending`, `distribute_emission` | See below. |
| Moving price | `update_moving_price` | Average of `min(price, 1)` with weight `SubnetMovingAlpha x age / (age + EMAPriceHalvingBlocks)`. |

The chain computes the gate's power as `exp(h x ln(bar/share))`
(`safe_pow`). Its `exp` fails in I32F32 once the result would pass
1.18e9 or fall under the inverse of that, and the chain then takes the
largest I32F32 for the power. For a share far under the bar that changes
nothing. A share far over the bar, more than 1,057 times at `h` = 3, is
shut out by it instead of let through. The largest share is 26 times the
bar today, so this is not active, but the model follows it: an exponent of
8, which the chain's settings allow, would shut out the largest subnet
(`tests/test_simulate.py`).

The chain's `ln` is `log2` divided by a `log2(e)` that is kept to 23
bits. Every logarithm is therefore too large by 1.3e-8 of itself, and the
power by `h x ln(bar/share)` times that. The model puts the same factor
in. With it the TAO emission of every subnet is the chain's to the rao in
the 400 blocks checked; without it the alpha injected was up to 3 rao off.

## Epochs

A subnet's epoch is due at its regular slot, at a `PendingEpochAt` set by
its owner or by an earlier full block, or once its tempo has elapsed
without one. At most `MaxEpochsPerBlock` subnets (2 today) run per block,
in the chain's iteration order; the others wait a block.

A subnet with Null consensus (`SubnetEpochConsensus`; seven subnets today)
has its block to itself: when one is due, the block has a single slot and
that subnet takes it (`epoch_schedule_for_block`). None of the 400 blocks
checked had such a subnet due together with another, so this rule comes
from the source and the tests alone.

The Yuma consensus decides which hotkey gets what. The totals per class do
not depend on it, and they are what the model moves:

- the owner cut is staked;
- miner emission is staked to miners, except the part the chain withholds
  because it went to the owner's own hotkeys; that part is burned or
  recycled as the subnet has configured;
- validator dividends are staked and raise every staker's alpha, which is
  the yield reported;
- root dividends are staked on the subnet for the root stakers;
- gamma shares are converted, as follows.

## Gamma shares

A subnet can give part of its alpha emission to gamma on other subnets.
That alpha collects in `PendingGammaEmission`. At the subnet's epoch it is
allotted to the shares and each share is converted
(`mint_gamma_emission_share`):

1. The alpha is sold into the subnet's pool. The swap fee is taken in
   alpha, and the chain sells that too, for the block author.
2. The TAO the sale paid buys alpha from the target's pool, again with the
   swap fee, and the alpha bought is burned.
3. The subnet owner is credited gamma for the burned alpha, valued at the
   lower of the target's gamma price and pool price, and at the TAO/USD
   price.

The chain converts a share only under these conditions, and the model
applies each of them:

- Gamma is enabled, on the network and on the target, and the subtokens of
  both subnets are enabled.
- The TAO/USD feed is at most 300 blocks old.
- The sale takes the subnet's pool price no further down than 2% under the
  higher of its pool price and its fast moving price. A larger sale is cut
  down to what fits. If the price is already under that floor, nothing is
  converted.
- The purchase takes the target's pool price no further up than 2% over
  the lower of its pool price and its fast moving price. The sale is cut
  down to the TAO that fits. If the price is already over that ceiling,
  nothing is converted.
- At least 0.1 gamma is minted.

Alpha that is not converted stays with its share
(`UnconvertedGammaEmission`) and is tried again at the next epoch. At
block 9,640,094 subnet 93 was 2.4% under its fast moving price, and the
chain converted its two shares an epoch later, at block 9,640,454. The
model does the same, and gives the pools of all three subnets of that
conversion to the rao (`tests/test_chain.py`).

The chain moves the fast moving price and the gamma price a little towards
the pool price in every block. The model reads both, and brings them up to
date when a conversion needs them, taking the pool price to have moved
evenly since the last time. Over 1,500 blocks that stays within 6e-7 of
stepping them every block. The gamma price rises by no more than its own
weight of itself per block, which binds while it is under half the pool
price; those blocks are stepped one by one.

## Scenarios

The chain never sells for anybody, so `hold` is the chain by itself. The
other scenarios add what recipients may do with what they are paid: each
names the fraction of miner, owner and root emission that is sold into the
pool in the block it is paid. The sale is made as an unstake is on chain:
with the swap fee, which the chain sells for the block author, and after
the chain's own work in that block, since a transaction follows
`block_step`. The gamma conversions and the price averages of the block
therefore see the pool as it was before the sale.

| Scenario | Miners | Owner | Root stakers |
|---|---|---|---|
| `hold` | keep | keep | keep |
| `miners_sell` | sell | keep | keep |
| `all_sell` | sell | sell | sell |

Scenarios are run side by side in the same arrays and do not affect each
other. More can be defined in `SCENARIOS`, as `name=miners:owner:root`.

## What is not modelled

Nothing can be known about these, so they are held as they are now:

- **Trades.** No staking, unstaking or swapping except the scenario's own
  sales.
- **Root stake and settings.** TAO staked on root, the TAO weight,
  emission weights, tempos and every other parameter stay constant.
- **Subnets.** None is registered or removed, and none starts emitting.
- **Miner burn.** `MinerBurned` is what the chain measured at each
  subnet's last epoch; the model applies it to every later epoch. Where an
  epoch measures something else, the alpha it burns or recycles differs:
  once in the 400 blocks checked, by 1.1 alpha.
- **Gamma switches and the price oracle.** Gamma stays enabled or disabled
  as it is, and the TAO/USD price stays the one last fed. If the feed is
  too old at the block, it is taken to stay so, and no share converts
  (`meta.network.gamma_minting`).

These are simplifications, with their measured size:

- **Root dividends are staked at the epoch.** On chain they are queued
  (`PendingBasketDeposits`) and credited to the validators' baskets over
  the following blocks, one hotkey per block. The totals agree; the chain's
  `TotalAlphaStaked` lags by tens of blocks. At block 9,640,408 the queue
  held 9,039 alpha network-wide, at most 2.4% of one subnet's staked alpha,
  0.0018% at the median.
- **Every root dividend is counted as paid.** The chain recycles a queued
  dividend it cannot credit, such as one earned by a hotkey that has left
  the root network. Over the 400 blocks checked this showed on 3 of
  51,681 subnet-blocks without trades, at most 3.0 alpha at a time. With
  the miner burn above, it is why `verify` shows `SubnetAlphaOut` without
  judging it.
- **Yield is the average over all staked alpha.** It is gross of each
  validator's take and ignores child keys, so a single delegation earns a
  little more or less.
- **A subnet with no miner incentive at all** hands its miner emission to
  its validators on chain. The model does not; no subnet is in that state
  today.
- **Every due epoch runs.** The chain skips an epoch whose input state it
  finds inconsistent and pays its emission with the next one. None was
  skipped in the 400 blocks checked.
- **Gamma deposits.** A conversion also fails on chain if the owner's
  gamma deposit on the target cannot be credited, which takes the owner
  hotkey there to belong to someone else. The model does not read
  deposits; no share was in that state over the blocks checked.
- **Rounding.** The gate is computed in float64, not I32F32. The alpha
  injected and the TAO left for the chain buy differ from the chain's by
  1 rao per block at most. On a low-priced subnet that rao buys some
  hundred rao of alpha, at most 256 over the 400 blocks checked. The
  chain's `exp` is a series of 32 terms, which is short for a share far
  under the bar: such a share gets up to 1.4% more than in the model, of
  an emission below one rao per block, so of nothing. The chain also
  takes back the few rao its divisions leave over in each block, so the
  model's TAO issuance runs that much ahead; it only decides when emission
  halves, next in about 7.9 million blocks.

## How it is checked

`python -m dtaostats verify --blocks N` reads N+1 consecutive blocks from
the node and simulates each one from the block before it. The coinbase and
the epochs run before any transaction of their block, so what they record
has to be reproduced on every subnet, whatever is traded: the TAO and alpha
injected, the alpha emitted, the TAO spent on chain buys, the moving price,
the five pending counters, the epoch schedule, and the alpha of every gamma
share that is left unconverted. Pools are compared on the subnets nobody
traded on: those whose trading volume grew by the chain's own swaps and
nothing else. The command exits with status 1 if anything is beyond 4
units of the last place (rao, or 2^-32 TAO for the moving price) and 1e-9
of the value.

The service makes the same check for every block it processes and writes
the outcome to `meta.check`. A runtime upgrade that changes the emission
logic shows up there, and in the log, at the first block.

The tests run this check offline on two recorded pairs of blocks, one of
them with a gamma conversion (`tests/test_chain.py`).

## When subtensor is upgraded

1. `dtaostats/storage.py`: a renamed, retyped or removed storage item shows
   up here and nowhere else. Defaults mirror the runtime's `ValueQuery`
   defaults.
2. `dtaostats/simulate.py`: each method names the runtime function it
   follows; compare those functions with the new source.
3. Run `python -m dtaostats verify --blocks 400` against a node on the new
   runtime. 400 blocks include an epoch of every subnet and a gate bar
   update. A node that prunes has the state of its last 256 blocks only;
   the window is then reported as far as that goes.
4. Set `CHECKED_SPEC` in `dtaostats/report.py`. Until then the service
   logs a notice that the runtime is newer than the model.
