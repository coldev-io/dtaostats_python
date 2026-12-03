# dtaostats backend

Reads subnet pool state from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv` in the formats dtaostats.io publishes today. It is a rewrite of the
old `tokenomics.py`, ported from the subtensor v498 source and checked against the
chain block by block.

- One run reads about 3,000 storage values in one `state_queryStorageAt` call, all
  pinned to one block hash. It takes about 2.5 s against the public node, so it could
  run every block.
- It has two runtime dependencies: `async-substrate-interface` and `numpy`.
- Every column of the old CSV is still there, in the same order. Where the old
  numbers were wrong, the column now holds the chain's value (see "Changes from the
  old script").

## Run

With Docker (the image is built on the official `python:3.12-slim`, pinned by digest):

```
docker compose up -d                 # writes ./data/dtaostats.json and .csv on every new block
docker compose logs -f
```

- The container runs under `init`, and the service never runs as root. It takes the
  owner of the data folder, or user 65534 if Docker had to create the folder.
- A healthcheck marks the container unhealthy if `dtaostats.json` is more than 5
  minutes old.

To feed the Part 1 frontend, point the output at its `data` folder, which it serves
first when the files are there:

```
DATA_DIR=../dtaostats_frontend/data docker compose up -d
```

Without Docker (Python 3.10 to 3.14; the tests pass on 3.10, 3.12, 3.13 and 3.14):

```
pip install .
python -m dtaostats            # loop
python -m dtaostats --once     # one run, then exit
python -m dtaostats --block 9632198 --save-snapshot snap.json   # a past block (archive node)
```

## Config

| Variable       | Default                                     | Meaning                         |
| -------------- | ------------------------------------------- | ------------------------------- |
| `NODE_URL`     | `wss://entrypoint-finney.opentensor.ai:443` | subtensor websocket             |
| `OUTPUT_DIR`   | `./data` (`/data` in Docker)                | where the two files are written |
| `INTERVAL`     | `12`                                        | seconds between block checks    |
| `DATA_DIR`     | `./data`                                    | host folder compose mounts      |
| `HORIZON_DAYS` | `1,7,28`                                    | price-drop horizons, in days    |
| `ROOT_SELLING` | `chain`                                     | `chain` or `none`, see below    |

- `HORIZON_DAYS` takes whole days from 1 to 365, ascending, no repeats. A horizon
  run's time grows with the longest horizon (28 days: about 48 s, see "Price drops").
- `ROOT_SELLING=chain` sells the root dividend α that reaches the validators'
  baskets; `ROOT_SELLING=none` never sells it. See "Root selling".
- A bad value makes the service exit at start with an error naming the variable;
  under Docker (`restart: unless-stopped`) it then restarts until the value is fixed.

- For past blocks, use an archive node such as `wss://archive.chain.opentensor.ai:443`.
- Every 12 s (one block) it checks the finalised head, which costs one call. A full
  run happens only when the block has moved, so the files track the chain block by
  block for about 2 to 5 calls per block. Set `INTERVAL=120` for the old cadence.
- Your own lite node is kinder to the public endpoints.

## Logging

One line at start with the settings:

```
2026-12-03 10:21:42,698 INFO settings horizon_days=1,7,28 root_selling=chain
```

Then one line per run:

```
2026-12-03 10:24:08,949 INFO run block=9640770 subnets=130 read_s=2.17 compute_s=0.04 total_s=2.21 root_sells=true dereg=40 horizon_from=9640766 node=ws://127.0.0.1:9944
```

The fields are:

- the block read;
- the subnets written;
- the time spent reading and computing (a block that starts a price-drop run also
  reads the root dividend queue, about 2 to 3 s; other blocks read in about 0.1 s);
- whether this run sold root's dividend α: true only with `ROOT_SELLING=chain` while
  the chain pays root dividends (see "Root selling");
- the subnet next in line for deregistration;
- the block the price drops were worked out from (`-` until the first run finishes);
- the node, as scheme, host and port only, so a key in a paid node URL never reaches
  the log (the full URL is also masked in error messages and tracebacks).

And one line per finished price-drop run (the root-selling run's counters):

```
2026-12-03 10:25:38,757 INFO horizon from=9640773 run_s=47.4 epochs=73996 gamma_due=5040 gamma_minted=5040 flushes=198360 basket_credits=2109760 unsold=560465 root_sold_alpha=2674274.221
```

- `gamma_due` and `gamma_minted`: subnet epochs with gamma to convert, and how many
  converted. They are equal while the TAO/USD feed is held (see "Price drops").
- `flushes`, `basket_credits`: basket drain turns and the credits they made;
  `unsold`: credits too small to sell (worth under 1 rao); `root_sold_alpha`: α sold.

A failed run logs `ERROR run failed: <reason>`. A network fault or timeout is one line
(a timeout with no message says "timed out"); any other error is logged with its
traceback, since it is probably a bug, and the service still carries on. A run that hangs is abandoned after 60
seconds, and closing a broken connection is given 10. The connection is rebuilt on the next run, and the old files stay in place
until a run succeeds.

## Node use per run

Measured at steady state:

| Call                       | Count | What for                                     |
| -------------------------- | ----: | -------------------------------------------- |
| `chain_getFinalizedHead`   |     1 | block to read                                |
| `state_queryStorageAt`     |     1 | every value in one batch                     |
| header and runtime version |   0-3 | only when the library rechecks the runtime   |

- That is 2 to 5 calls a run (measured on a local finney lite node over 29 runs on
  3 Dec 2026).
- A block that starts a price-drop run (one in about four, as a run takes about
  48 s) also reads the root dividend queue: the dividend, queue and deferred-rate
  maps by key page, the takes, root stakes and fund shares in one batch, and each
  root validator's basket through the runtime API `get_validator_basket` (62
  `state_call`s at 9,640,718). The first run after a start made 102 calls in all,
  the netuid list included.
- The netuid list (`state_getKeysPaged` twice and a flag read, 3 calls) is kept between
  runs. The batch also reads `TotalNetworks` and each listed netuid's `NetworksAdded`;
  the list is taken again, at the same block, when the count differs from the one seen
  when it was taken, when a listed netuid is gone, or when the runtime changes.
- Storage keys are built once, and kept until the runtime or the subnet list changes.
- Big maps (`Alpha`, `Incentive`, `Keys`) are never read; of `TotalHotkeyAlpha`
  only the root validators' root stake is.
  `TotalAlphaStaked` gives the per-subnet stake total and `MinerBurned` the burn
  figure.

## Data contract

`dtaostats.csv` has the same 48 columns in the same order, one row per subnet,
sorted by price. The 4-decimal columns keep 4 decimals and the rest keep full
precision, as before.

With other `HORIZON_DAYS`, the three price-drop columns are replaced, in the same
place, by one column per horizon, in the order given:

- 1, 7 and 28 days keep their old names: `price_drop_one_day%`,
  `price_drop_one_week%` and `price_drop_four_weeks%`;
- any other horizon is named by its days, such as `price_drop_14d%`.

The Part 1 frontend reads the 1-week and 4-week drops by these old names, so it
leaves those cells empty when 7 or 28 is not in `HORIZON_DAYS`.

A name always says what the column holds, so a reader never takes a 14-day drop for
a 1-week one, which keeping the old names by position would do. A reader of the
default file sees no change, and one that looks columns up by name keeps working for
any horizon list that includes 1, 7 and 28. `net_yield_per_4week%` and
`est_yield_per_4week%` always use the 28-day drop, as their names say, and the
simulation runs to 28 days for them even when 28 is not listed.

`dtaostats.json` keeps `time`, `block`, and one `snNN` object per subnet. Each object
has the old keys in the old order:

- `price`, `trading_price`, `low_price`;
- `tao_in`, `alpha_in`, `alpha_out`, `alpha_held`, `alpha_burned`, `alpha_ratio`;
- `tao_locked`, `tao_dereg_excess`, `liq_price`, `root_prop`;
- `yield_4wpct`, `burnpct`.

New keys. They are additive: a reader of the old format can ignore them. The
`snNN.*` and `totals` fields are the optional ones the Part 1 frontend reads.

| Field                    | Meaning                                                    |
| ------------------------ | ---------------------------------------------------------- |
| `snNN.moving_price`      | `SubnetMovingPrice`, which drives emission and dereg order |
| `snNN.dereg`             | `"now"` for the subnet the chain prunes next, else `""`    |
| `settings`               | `horizon_days` and `root_selling` used for this file       |
| `totals.emission`        | τ per block emitted to subnets (0.5 since the halving)     |
| `totals.root_selling`    | τ value per block of root's dividend α sold (0 if not)     |
| `totals.burned_as_alpha` | τ value per block of α burned or recycled, gamma included  |
| `block_time`             | chain timestamp of `block`, in seconds                     |
| `horizons`               | per horizon: `days`, `miners_sell`, `from_block`, `run_s`  |

- `horizons` has Part 3's shape. `from_block` is the block whose state the price
  drops were worked out from, and `run_s` how long that took; here one run does every
  horizon, so they share both. In the service it is older than
  `block`, by up to one run. Until the first run finishes (about 50 s after a start),
  the drop and 4-week yield cells are empty in the CSV and `null` in the JSON, and
  `from_block` is `null`. The frontend shows them as `-`.
- `time` keeps its old meaning: the moment the file was written. The live site's
  `time` is about 193 s after its block, so it means write time. Keeping it means
  "how fresh is this file" checks still work. The chain's own time is in
  `block_time`.
- `burnpct` keeps its old scale, 0.41 × `miner_burn` / 100. This is not each
  subnet's own miner slot (sn20 has 0.60, sn119 0.576). The frontend turns
  `burnpct` back into `miner_burn` by dividing by 0.41, so this keeps the JSON and
  the CSV giving the same figure. The true share of emission withheld is miner slot
  × `MinerBurned`, and that is what the emission model and `totals` use.
- **Writes.** Both files are written to temp names in the output folder, then renamed
  back to back. A reader never sees half a file. A CSV and JSON from different runs
  can only be paired for the moment between the two renames.

## How the numbers are worked out

Notation: T = τ in the pool, A = α in the pool, P = protocol α (bought by chain
buys), H = α held (staked plus P). Everything is read at one block.

### Pool columns

These come straight from storage: `SubnetTAO`, `SubnetAlphaIn`, `SubnetAlphaOut`,
`TotalAlphaStaked`, `SubnetProtocolAlpha` and `RootProp`. The closed forms are
unchanged:

- `tao_locked` = T·A/(A+H−P)
- `low_price` = tao_locked/(A+H−P)
- `eq_price` = T·A/((A+H)/2)²
- `liq_price` = T/H for subnets registered up to `TaoInRefundDeploymentBlock`, else
  T/(A+H)

`trading_price` is the Balancer pool price, (1−w)/w · T/A, where w is the τ weight
in `Swap.SwapBalancer`.

### Emission

`dtaostats/emission.py` ports `get_shares`, `get_subnet_block_emissions` and
`get_subnet_terms`:

1. Each subnet's EMA price share is multiplied by (1 − `MinerBurned`) and
   renormalised.
2. The result goes through the emission gate, s/(1+(θ/s)^h). Every 360 blocks, θ is
   reset to the 48th largest share.
3. Subnets with emission disabled get nothing, and their share goes to the rest.
4. The injection is capped at RootProp × α emission. The τ left over buys α
   (a chain buy).

### Yields

Stakers get the subnet's validator slot (`SubnetEmissionWeights[3]`) minus root's
cut, min(0.4100023·RootProp, slot), divided by the staked α. 0.4100023 is
(1 − 11796/65535)/2, the chain's default validator share. Week, 4-week and year are
7, 28 and 365.25 times the day, as before.

### Price drops

`dtaostats/simulate.py` steps every subnet forward together, one block at a time, in
the order of the chain's block hook (`coinbase/block_step.rs`), with no trading:

1. Emission shares from the moving prices, through the gate, with the root sell flag.
2. The injection under the RootProp cap, a chain buy with the excess τ, and the α
   emission split into its slots: burn, recycle, the miners' and root's shares held
   until the epoch, and gamma's.
3. The epoch schedule (`drain_pending`: tempo, deferred epochs, at most
   `MaxEpochsPerBlock` a block). At a subnet's epoch, the withheld miner α is burned
   or recycled, root's α is queued for the validators' baskets (see "Root
   selling"; both as at the last epoch the chain ran, see "Simulating the actors"),
   and the gamma shares are converted: the α is sold down to a 2% floor,
   the τ buys the target's α up to a 2% ceiling, and that α is burned
   (`subnets/gamma.rs` 344). Swap fees apply. With `est_yield_per_4week%` only, the
   miners' unburned α is sold too.
4. The basket drain: one validator's queued root α a block
   (`staking/basket_flush.rs` 370).
5. The moving prices: the slow EMA that sets emission shares, the fast EMA the
   drain and gamma use as their anchor, and gamma's price
   (`staking/stake_utils.rs` 53).
6. The block's transactions, which the model assumes: with `ROOT_SELLING=chain`,
   the root stakers claim what the drain deposited for them (the shares it minted are
   burned, the α sold; see "Root selling"). The TAO/USD feed is held at its last value
   (see below).

The shares therefore move as the moving prices follow the pools, as on chain, and
each subnet's emission depends on every other's. That is why the subnets are stepped
together.

**The TAO/USD feed.** The gamma mint needs a TAO/USD price fed in the last 300
blocks (`subnets/tao_usd_price.rs` 22). Otherwise it fails with
`TaoUsdPriceUnavailable` and gamma stops. The oracle feeds it from outside the
chain, so the model holds the oracle's last feed: it is fed again each block with
the same value (`do_feed_tao_usd_price`), and the accepted price climbs towards it
at the chain's 0.0066% a block. Part 3 does the same through the runtime's own call.

The pools are Balancer pools, as on chain. A pool's price is its τ/α ratio times its
weight ratio, and a sale or purchase uses the weighted formula (`exp_base_quote`,
swap `balancer.rs` 139-212). Emission puts its τ and α into the pool as whole rao and
moves the weights so that the price stays (`adjust_protocol_liquidity`, swap `impls.rs`
99-171; `balancer.rs` 259-295). A swap's α fee is sold into the same pool for the block
author (`settle_alpha_fee_to_author`, `stake_utils.rs` 1138), so the whole input ends up
in the pool. The weights start within a millionth of 50/50; at that size they still
decide whether a credit passes the basket's 2% checks, which is why they are kept.

Each run records the spot price drop (τ/α) at each of `HORIZON_DAYS` (1, 7 and 28 by
default), and at 28 days for the 4-week yields. A 28-day run is 201,600 blocks: 43 s
(`none`) to 52 s (`chain`), 1.5 to 1.8 s a day, in Python with numpy, measured on an M1
Max with other jobs running. There are two runs, one with the miners selling too. In the service they run in two worker processes, so each
block's files use the newest finished run (see "Data contract"). `--once` and
`--block` wait for their own block's run.

### Dereg

A port of `get_network_to_prune`. The candidate is the subnet with the lowest
`SubnetMovingPrice` among those past `NetworkImmunityPeriod`. Ties go to the oldest.

## Changes from the old script

Each of these is deliberate. `tools/compare_live.py` compares every column with the
live site at the live file's own block. On 2 Dec 2026 (block 9,632,535):

- These columns match to float rounding (3e-15 relative or better): `registered_at`,
  the prices, the pool amounts, `alpha_held`, `alpha_protocol`, `tao_locked`,
  `liq_price` and the ratios.
- `tao_dereg_excess` matches to 8.7e-6 relative (at most 2.5e-4 τ). The old script's
  exact form differs from T·((A−H)/(A+H))² in the 6th digit, and was not recovered.
- These match from the 8th digit on: the scenario inputs `TH` to `abought`.
- Yields match wherever the validator slot is the default 41% (median difference 0).
- The other differences are the changes listed below.

| Column(s)                         | Old                                      | Now                                       |
| --------------------------------- | ---------------------------------------- | ----------------------------------------- |
| `alpha_out`                       | `SubnetAlphaOut` plus a stale add-on     | `SubnetAlphaOut`                          |
| `alpha_burned`, `alpha_burned%`   | `alpha_out` − held                       | `AlphaAssets.AlphaBurned`                 |
| `yield_*`, `net_yield_*`          | fixed 41% validator share                | the subnet's validator slot, minus root   |
| `price_drop_*`, `est_yield_*`     | full price share, no gate                | the chain's block hook, block by block    |
| `miner_burn`, `burnpct`           | owner hotkey's share of `Incentive`      | `MinerBurned`                             |
| `root_prop`                       | worked out with the inflated `alpha_out` | `RootProp` from storage                   |
| `F`, `gain*`                      | an undocumented scenario                 | left empty                                |

- **`alpha_out`.** The old script added 17,473 α to netuids 1 to 64, 4,950 to 65
  and 2,003 to 66, re-registered netuids included. The chain's migration
  `migrate_fix_rao_alpha_out_accounting` has already made the true correction.
- **`alpha_burned`.** The old figure counted emission still waiting to be paid out
  as burned. For example, sn86 showed 388 α "burned" when nothing had been burned.
  - The chain's counter covers blocks before 8,283,784 through the
    `migrate_backfill_historical_alpha_burned` reconstruction.
  - As a result, α out − α held − α burned is no longer zero, and its sign splits
    at block 8,283,784, where the chain's counter began.
  - The 24 subnets registered after that block show +58 to +598 α, which is
    emission not yet paid out.
  - The 104 registered before it are all below +18 α, down to −7,445 α (sn104).
    Their burned figure starts from the constants that
    `migrate_backfill_historical_alpha_burned` reconstructed at block 8,283,784,
    and those come to more than α out minus α held today.
  - The frontend's tooltip "α out − α held = α burned" therefore no longer adds up
    exactly.
- **Yields.** sn119 gives validators 9.4% of its emission, so its yield is 0.001% a
  day, not 0.29%. Where the slot is the default 41%, the numbers match the old ones.
- **Price drops.** The one-block replay test below shows these are the shares the
  chain pays: big subnets above the gate get more, and small ones get less. The
  shares then move every block with the moving prices, and root's α follows the
  chain's basket flow (see "Price drops" and "Root selling").
- **`miner_burn`.** It uses `MinerBurned`, the share of the last epoch's miner
  incentive withheld for owner hotkeys. The chain uses this same figure for emission
  shares.
  - The old and new figures agree on 124 of 128 subnets. At block 9,632,198 they
    differ on sn12, sn43, sn44 and sn93.
  - On those four, the chain's own burn counter over the 1,440 blocks before
    9,632,198 confirms `MinerBurned` and not the old numbers:

    | Subnet | Old  | `MinerBurned` | Burn counter |
    | ------ | ---- | ------------- | ------------ |
    | sn93   | 100% | 2%            | 2%           |
    | sn44   | 100% | 0%            | 0%           |
    | sn12   | 0%   | 99.4%         | 99.4%        |
    | sn43   | 0%   | 79%           | 79%          |
- **`totals.burned_as_alpha`** is 0.0803 τ per block at block 9,632,198. The live
  footer shows 0.085. The parts:
  - miner α withheld on each subnet's own miner slot: 0.0697;
  - the burn and recycle slots: 0.0035;
  - gamma buys: 0.0071.
  - The old footer, 0.41 × `miner_burn` × α emission × price, gives 0.0846 with
    the old `miner_burn` and 0.0714 with `MinerBurned`. The old figure is high
    mainly because of sn44 (+0.0108) and sn93 (+0.0056).
- **`root_prop`.** It differs from the old one by a median of 6e-5, and by up to
  0.014 on the re-registered netuids 7, 35 and 47.

### Root selling

On subtensor v498 the chain never sells root's dividend α itself. Its path, from the
chain source (paths under `pallets/subtensor/src`):

1. Each block, root's share of a subnet's α emission, min(0.4100023 × RootProp,
   validator slot), is set aside until the subnet's epoch while the sum of moving
   prices is above 1. Otherwise the chain recycles it (`coinbase/run_coinbase.rs`,
   `emit_to_subnets` and `get_network_root_sell_flag`).
2. At the epoch it is split between the root validators. Each validator's take is
   staked to that validator and is never sold. The rest is queued for the
   validator's basket (`coinbase/run_coinbase.rs` 940-975,
   `staking/deferred_dividends.rs` 167). With no validator to pay, it is recycled
   (`coinbase/run_coinbase.rs` 1079-1085).
3. Each block the basket drain takes one validator's queued rows, in storage key
   order from a cursor, and adds them to its basket as α held on each subnet, with
   no sale (`staking/basket_flush.rs` 370). These rows stay queued: a row worth under
   0.0005 τ at the fast price, and a batch outside the drain's price limits. A credit
   to a holding the pool cannot buy back is recycled. 4,488 rows (8,847 α) were
   queued at block 9,640,423.
4. Stakers redeem their baskets when they choose to claim (`claim_root`). A claim
   sells the claimant's slice of each holding into its pool, fee-free. Nothing claims
   on anyone's behalf (`coinbase/block_step.rs` 34).

Steps 1 to 3 follow the chain: its own code in Part 3, a port of it in Part 2. Both
start from the queue, cursor, baskets, takes and deferred rights read at the start
block. Only step 4 is assumed, and `ROOT_SELLING` sets it:

- `chain` (default): each block, after the block hook, the root stakers claim what
  the drain deposited for them in that block, as a transaction would. The fund
  shares the deposit minted are burned, as a claim burns the shares it redeems
  (`staking/claim_root.rs` 981-987), and the deposited α is sold into its origin
  pool, fee-free (`sell_basket_alpha_for_root_tao`, line 2179). So a fund's value
  per share moves only with its pools, and its share count stays where it started.
  A credit worth under 1 rao cannot be sold, so it stays in the basket. α that mints
  no shares has no claimant and stays too: a deposit with no root stakers, a
  deferred validator's fund share (`staking/deferred_dividends.rs` 106-123), and in
  `refresh` the dividends the baskets' holdings earn.
- Where this differs from a real claim: a claim of s shares out of P sells s/P of
  every holding in the basket (`proportional_take`, `claim_root.rs` 841-842), not
  the newest credits. Selling the new credits on their own pools keeps the sale
  where the dividend arose and needs no valuation of the whole basket each block.
- `none`: nothing is claimed, so root's α stays in the baskets.

Two more assumptions, the same in both parts:

- At each epoch, root's α is split between validators by their share of that
  subnet's last epoch read at the start (`RootAlphaDividendsPerSubnet` grossed up by
  each take), held for the whole horizon. The chain splits by the epoch's own
  dividends, which move with stakes and weights. The total split is the chain's: at
  block 9,640,440, sn107's queue grew by 35.93309 α here and by 35.93646 α on chain.
- Stakes, takes, weights and baskets change only through these flows.

`totals.root_selling` is the τ value per block of root's whole share, takes
included, at the spot price. It is 0 with `none` or when the chain recycles root's
share.

### Simulating the actors

A horizon leaves out trading by design: nobody stakes, unstakes or swaps. Everything else
should go on as it does on chain. Some of the chain's inputs come only from outside actors,
through transactions, and in a run with no transactions they stop. Each one is listed here,
with how the two parts handle it (paths under `pallets/subtensor/src` unless named).

1. **The TAO/USD oracle.** The gamma mint needs a price fed in the last 300 blocks
   (`subnets/tao_usd_price.rs` 22, `TAO_USD_PRICE_MAX_AGE` in `lib.rs` 323). With no
   feed, gamma stops converting about 300 blocks into a run. Both parts: the oracle feeds
   its last value again every block (`do_feed_tao_usd_price`, line 31), and the accepted
   price climbs to it at the chain's own rate. Trade-off: the USD price stays flat for the
   whole run. No forecast of TAO/USD is attempted.
2. **Validators setting weights.** Yuma counts a validator only while its `LastUpdate` is
   within the activity cutoff (`epoch/run_epoch.rs` 718-733, `get_activity_cutoff_blocks`
   in `utils/misc.rs` 647). With no `set_weights`, every validator passes the cutoff, and
   Yuma then pays no incentive. The miners' α goes to the validators by stake
   (`epoch/run_epoch.rs` 1158-1169, `coinbase/run_coinbase.rs` 1057-1062), and
   `MinerBurned` becomes 0 (line 892). There are two models, chosen in Part 3 by `WEIGHTS`:
   - `refresh`, Part 3's default. Before each epoch, every validator that was active at
     the subnet's first epoch in the run sets its last weights again, so its `LastUpdate`
     is the current block, as `set_weights` leaves it. A weight on a uid that registered
     after its setter last set weights is dropped first: the epoch masks such a weight
     (`epoch/run_epoch.rs` 873-878), and moving `LastUpdate` on would otherwise bring it
     back, which no `set_weights` call does. Then the chain's whole epoch runs
     (`distribute_emissions_to_subnets`, `coinbase/run_coinbase.rs` 553): Yuma, the
     dividends and incentives, and root's queue. Weights already committed and due are
     revealed first, as the block hook does (`reveal_crv3_commits`,
     `coinbase/block_step.rs` 18). No new drand pulse arrives in a run, so nothing
     committed later is revealed. Stakes, bonds and the baskets' own holdings earn and
     move as on chain. `--verify` checks this path against the chain's own hooks at every
     epoch it meets (check 5).
   - `held`, Part 2's only model. Each epoch repeats the outcome of the last epoch the chain
     ran, read at the start block: root's split between validators
     (`RootAlphaDividendsPerSubnet`, grossed up by each take) and the share of miner α
     withheld (`MinerBurned`). Yuma is not run. That is what the chain would do if
     validators kept their weights and nobody's stake moved. It leaves out the dividends
     that the baskets' holdings earn as stakers of their validators. Those dividends were
     7,915 α in a day from block 9,641,335, against 16 α of fund credits under `held`.
     Each validator's take is not staked either. On chain it is staked to the validator
     (`coinbase/run_coinbase.rs` 945-958), which moves no pool, and with no Yuma nothing
     here reads that stake. Staking it would need a node read for every validator's stake
     on every subnet: a run that did so on 3 Dec 2026 did 8 s of work in its first
     6.5 minutes, waiting on the node.
   - Why `refresh` is the default: it runs the chain's own code with the validators doing
     what they do, and it matches the chain exactly at each epoch. Its cost is speed and
     reads. In the same conditions, a 7-day run took 3,108 s against 2,806 s (11% more).
     A 1-day run took 690 s against 549 s, and read about 346,000 values from the node
     against 32,000, nearly all in its first 3,000 steps. Part 2 cannot run Yuma, so it
     uses `held`, and so does the Part 2 v Part 3 comparison.
3. **Timelocked weight reveals.** These are covered by 2. In `held`, weights are not read.
4. **Root claims.** These are covered by `ROOT_SELLING` (see "Root selling").
5. **Left out, as trading, or because they do not move a pool:**
   - registrations of neurons and subnets, so no subnet is dissolved to make room for a
     new one;
   - changes to takes, hyperparameters and child keys (`try_set_pending_children`);
   - deposits into baskets and gamma;
   - the block hook's upkeep of registration prices, the beta index and root coldkeys.

   None of these moves α or τ in a pool unless someone trades.

How far apart the two models are (Part 3, `ROOT_SELLING=chain`, both run from the same
block at the same time). The number of subnets out of 132 whose price drop differs by
more than 0.1 and by more than 1 percentage point:

| Horizon | From      | Over 0.1 pp | Over 1 pp | Largest             |
| ------- | --------- | ----------- | --------- | ------------------- |
| 1 day   | 9,642,383 | 17          | 1         | sn84, 16.10 v 14.96 |
| 7 days  | 9,641,013 | 41          | 14        | sn76, 20.41 v 22.85 |
| 28 days | not run   |             |           |                     |

- The 1-day pair is from the current code (3 Dec, after the claims burn their shares). The
  7-day pair is from an earlier build, when the epoch's basket credits were still sold; it
  was not repeated because `refresh` from 9,642,432 failed on the lite node (see Part 3's
  README, "Limits").
- Most of the gap is the dividends the baskets' holdings earn as stakers of their
  validators under `refresh` (7,927 α in the day), which `held` leaves out, and the rest is
  stakes and bonds moving.
- With no weights set at all (`--epoch void`), 92 subnets moved by more than 0.1 pp at
  7 days against `held`, and 28 by more than 1 pp (earlier build).
- A 28-day pair takes about 4 hours and needs a node with the start block's state for that
  long. Run it with `dtaostats-native --horizon 28 --block N --epoch refresh` and again
  with `--epoch held`.

## Tests

```
pip install '.[test]'
pytest                                            # offline, about 10 s
DTAOSTATS_ONLINE=1 pytest tests/test_online.py    # live one-block replay
python tools/compare_live.py                      # compare with dtaostats.io at its block
```

The offline tests use these fixtures:

- chain snapshots saved at blocks 9,632,198 and 9,632,199, and at 9,632,159 and
  9,632,160 (a gate refresh block), on v497;
- chain snapshots saved at blocks 9,640,439 and 9,640,440 (a gate block with an
  epoch on sn107), on v498, with the root dividend queue and baskets;
- the files dtaostats.io published at block 9,632,198.

They check:

- the CSV header, the row set and order, the number formats, and the JSON keys;
- 19 columns against the old output to 1e-13 relative, and `tao_dereg_excess` to
  1e-5;
- `underwater` against the old output on all 128 rows;
- each deliberate change: the stale add-on, the burn counter, the validator slot,
  and the dereg candidate (sn40);
- the one-block replay (below);
- the gate bar recomputed at block 9,632,160, which must equal what the chain stored;
- gamma flows and the burned total;
- the halving schedule and the paired atomic write;
- the simulation against the chain (`tests/test_simulate.py`): from block 9,640,439
  it predicts what the block hook wrote at 9,640,440. That covers the moving prices
  (to the I96F32 step), the fast and gamma prices and α issuance (1e-12), the gate
  bar, the basket drain's cursor, and sn107's root α queued without the takes (to
  0.02%). It also checks that the shares move over a day; that gamma mints at
  every epoch with the feed held and stops without it; and that root selling sells
  only what reaches the baskets;
- the service loop (`tests/test_loop.py`): after a dropped connection it reconnects,
  and it skips a block it has already written; network errors log one line, other
  errors their traceback, and the node URL is logged without its key;
- the settings (`tests/test_settings.py`): `HORIZON_DAYS` and `ROOT_SELLING` parsing
  and rejects, the column names for other horizons, the columns at 1, 14 and 90
  days (the 1-day drop and 4-week yields unchanged), `ROOT_SELLING` reaching the
  simulation, empty cells before a first run, and the run line's `root_sells`;
- the kept netuid list (`tests/test_chain.py`, a fake node): not listed again while
  unchanged, listed again for a new subnet, a dissolve plus register at the same
  count, and a runtime upgrade.

**One-block replay.** From the state at block B, the test predicts each subnet's τ
emission, chain-buy τ, α injection and α emission in block B+1. It then compares
them with what the chain recorded.

- The τ figures match to within 3 rao (fixed-point truncation).
- The α injection matches to within 50 rao.
- Ten random blocks between 9,601,938 and 9,630,965 also stayed within 2 rao (on
  v497; v498 left the coinbase code unchanged).

## Code

| File                    | What it does                                        |
| ----------------------- | --------------------------------------------------- |
| `dtaostats/chain.py`    | websocket client, storage keys, one batched read    |
| `dtaostats/model.py`    | raw chain integers (fixed point) into floats        |
| `dtaostats/emission.py` | per-block emission, ported from subtensor v498      |
| `dtaostats/simulate.py` | price-drop simulation, all subnets block by block   |
| `dtaostats/metrics.py`  | every column, the dereg candidate and the totals    |
| `dtaostats/output.py`   | CSV and JSON text, paired atomic write              |
| `dtaostats/__main__.py` | config, loop, logging                               |
| `tools/compare_live.py` | per-column comparison with the live site            |

### Dependencies

- **`async-substrate-interface`** is the only one, and it is pinned. It brings
  `websockets`, `xxhash`, `cyscale` and `aiosqlite`, and it is the library
  `bittensor` itself uses.
- **`numpy`** steps every subnet's pool at once in each simulated block.
- **`pytest`** is needed only for the tests.

## Not done

- **`F`, `gain`, and `gain100` to `gain140000`.** They describe a 3,000 τ scenario
  whose formula could not be recovered from the old output, so they are left empty
  rather than filled with guesses.
  - The scenario's inputs that have a closed form are written: `TH`, `TH0f`, `phi`,
    `stakef`, `adebt`, `X1`, `X2`, `abought` and `w2`. So is `underwater`, which is
    `abought` < `adebt` (the α bought would not cover the α debt). That matches all
    128 rows at block 9,632,198; the closest row is 0.25% from the line.
  - What is known, from all 128 rows at block 9,632,198 (all exact, to the last bit
    where stated):
    - `gain` = `tao_in` × (1 − `F`), to the last bit, and `gain` = `gain3000`. So
      every `gainN` is `tao_in` × (1 − F) for the same scenario with N τ in place of
      `TH`, and the 8 gain columns all reduce to F.
    - F depends only on x = N/`tao_in`: the 896 points (7 sizes × 128 rows) lie on
      one smooth curve (median 9e-10 from a curve through their neighbours).
    - For x ≤ 0.05 (`stakef` = 0), F = 1 + x, so `gainN` = −N.
    - Above that, with s = x − 0.05: F falls from 1.05 with slope about −0.2305,
      crosses 1 at x ≈ 0.358, crosses (1 − `phi`)² = 0.9025 near s = 19, bottoms out
      at about 0.9017 near s = 75, then climbs back slowly towards 0.9025 (0.90237 at
      s = 1,337). There (F − 0.9025)·s grows like −0.043·ln s, so F is not a rational
      function of s.
    - With X1 = q/(q+s) and X2 = (1+s)/(q+s), q = (1 − `phi`)², the scenario's pool
      reads as: τ at q·T, a stake of s·T, then a buy of (1 − q)·T that takes
      `abought`, ending with T·(1+s) τ in the pool.
  - Tried and rejected (none within 4 decimals on all rows): rational functions of s
    up to degree 3 over 3 (worst error 5e-5); every sum of up to three of 22 terms in
    s, X1, X2, their logs and square roots (2e-5); powers of X1, X2, q+s and 1+s
    with fitted exponents (2e-4). The log-like tail hints at a weighted-pool power
    or a stepped process inside the old script, which the output alone does not pin
    down.
  - The frontend shows none of these columns.
- **The footer's "increase of locked τ".** Its formula was not confirmed, so
  `totals` leaves it out.
- **Gamma deposits.** A gamma mint also credits the owner's gamma deposit, which can
  fail (for example when the owner coldkey does not own the owner hotkey). The model
  assumes it succeeds. Part 3 runs the chain's code, and over a day from block
  9,640,423 every one of the 180 mints due succeeded there.
- **The `marker` field.** It is not written. The frontend works the markers out from
  `registered_at`.
