# dtaostats backend

Reads subnet pool state from a subtensor node and writes `dtaostats.json` and
`dtaostats.csv` in the formats dtaostats.io publishes today. It is a rewrite of the
old `tokenomics.py`, ported from the subtensor v497 source and checked against the
chain block by block.

- One run reads about 3,000 storage values in one `state_queryStorageAt` call, all
  pinned to one block hash. It takes about 2.5 s against the public node, so it could
  run every block.
- It has one runtime dependency: `async-substrate-interface`.
- Every column of the old CSV is still there, in the same order. Where the old
  numbers were wrong, the column now holds the chain's value (see "Changes from the
  old script").

## Run

With Docker (the image is built on the official `python:3.12-slim`):

```
docker compose up -d                 # writes ./data/dtaostats.json and .csv every 2 minutes
docker compose logs -f
```

To feed the Part 1 frontend, point the output at its `data` folder, which it serves
first when the files are there:

```
DATA_DIR=../dtaostats_frontend/data docker compose up -d
```

On Linux, also set `UID=$(id -u) GID=$(id -g)` so the files belong to you. The folder
must already exist.

Without Docker (Python 3.10 or later):

```
pip install .
python -m dtaostats            # loop
python -m dtaostats --once     # one run, then exit
python -m dtaostats --block 9632198 --save-snapshot snap.json   # a past block (archive node)
```

## Config

| Variable     | Default                                     | Meaning                         |
| ------------ | ------------------------------------------- | ------------------------------- |
| `NODE_URL`   | `wss://entrypoint-finney.opentensor.ai:443` | subtensor websocket             |
| `OUTPUT_DIR` | `./data` (`/data` in Docker)                | where the two files are written |
| `INTERVAL`   | `120`                                       | seconds between runs            |
| `DATA_DIR`   | `./data`                                    | host folder compose mounts      |
| `SIM_STEP`   | `20`                                        | blocks per simulation step      |

- For past blocks, use an archive node such as `wss://archive.chain.opentensor.ai:443`.
- A run is skipped if the finalised block has not changed.
- Your own lite node is kinder to the public endpoints.

## Logging

One line per run:

```
2026-12-02 06:27:05 INFO run block=9632394 subnets=128 read_s=1.14 compute_s=1.30 total_s=2.44 root_sells=true dereg=40 node=wss://...
```

The fields are:

- the block read;
- the subnets written;
- the time spent reading and computing;
- whether the chain is paying root dividends (see "Root selling");
- the subnet next in line for deregistration;
- the node.

A failed run logs `ERROR run failed: <reason>`. The connection is rebuilt on the next
run, and the old files stay in place until a run succeeds.

## Node use per run

Measured at steady state:

| Call                       | Count | What for                                     |
| -------------------------- | ----: | -------------------------------------------- |
| `chain_getFinalizedHead`   |     1 | block to read                                |
| `state_getKeysPaged`       |     2 | list of netuids (`NetworksAdded`)            |
| `state_queryStorageAt`     |     2 | netuid flags, then every value in one batch  |
| header and runtime version |   0-3 | only when the library rechecks the runtime   |

- Storage keys are built once, and kept until the runtime or the subnet list changes.
- Big maps (`Alpha`, `TotalHotkeyAlpha`, `Incentive`, `Keys`) are never read.
  `TotalAlphaStaked` gives the per-subnet stake total and `MinerBurned` the burn
  figure.

## Data contract

`dtaostats.csv` has the same 48 columns in the same order, one row per subnet,
sorted by price. The 4-decimal columns keep 4 decimals and the rest keep full
precision, as before.

`dtaostats.json` keeps `time`, `block`, and one `snNN` object per subnet. Each object
has the old keys in the old order:

- `price`, `trading_price`, `low_price`;
- `tao_in`, `alpha_in`, `alpha_out`, `alpha_held`, `alpha_burned`, `alpha_ratio`;
- `tao_locked`, `tao_dereg_excess`, `liq_price`, `root_prop`;
- `yield_4wpct`, `burnpct`.

New keys (the optional fields the Part 1 frontend reads):

| Field                    | Meaning                                                    |
| ------------------------ | ---------------------------------------------------------- |
| `snNN.moving_price`      | `SubnetMovingPrice`, which drives emission and dereg order |
| `snNN.dereg`             | `"now"` for the subnet the chain prunes next, else `""`    |
| `totals.emission`        | τ per block emitted to subnets (0.5 since the halving)     |
| `totals.root_selling`    | τ value per block of root's dividend α, if sold            |
| `totals.burned_as_alpha` | τ value per block of α burned or recycled                  |

- `time` is now the block's chain timestamp, not when the script ran.
- `burnpct` keeps its old scale, where 0.41 means the whole miner share is burned.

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
cut, min(0.41·RootProp, slot), divided by the staked α. Week, 4-week and year are
7, 28 and 365.25 times the day, as before.

### Price drops

`dtaostats/simulate.py` runs each subnet for 28 days at its current emission, in
steps of 20 blocks. Each step has:

- an injection at the pool price, under the cap;
- a chain buy with the excess τ;
- root's dividend α sold into the pool;
- for `est_yield_per_4week%` only, the miners' unburned α sold as well.

It records the price at 1, 7 and 28 days. All 128 subnets take about 1.2 s in plain
Python.

### Dereg

A port of `get_network_to_prune`. The candidate is the subnet with the lowest
`SubnetMovingPrice` among those past `NetworkImmunityPeriod`. Ties go to the oldest.

## Changes from the old script

Each of these is deliberate. `PART2_ACCURACY.md`, which comes with the submission,
compares every column with the live site.

| Column(s)                         | Old                                      | Now                                       |
| --------------------------------- | ---------------------------------------- | ----------------------------------------- |
| `alpha_out`                       | `SubnetAlphaOut` plus a stale add-on     | `SubnetAlphaOut`                          |
| `alpha_burned`, `alpha_burned%`   | `alpha_out` − held                       | `AlphaAssets.AlphaBurned`                 |
| `yield_*`, `net_yield_*`          | fixed 41% validator share                | the subnet's validator slot, minus root   |
| `price_drop_*`, `est_yield_*`     | full price share, no gate                | chain shares, gate, cap and chain buy     |
| `miner_burn`, `burnpct`           | owner hotkey's share of `Incentive`      | `MinerBurned`                             |
| `root_prop`                       | worked out with the inflated `alpha_out` | `RootProp` from storage                   |
| `F`, `underwater`, `gain*`        | an undocumented scenario                 | left empty                                |

- **`alpha_out`.** The old script added 17,473 α to netuids 1 to 64, 4,950 to 65
  and 2,003 to 66, re-registered netuids included. The chain's migration
  `migrate_fix_rao_alpha_out_accounting` has already made the true correction.
- **`alpha_burned`.** The old figure counted emission still waiting to be paid out
  as burned. For example, sn86 showed 388 α "burned" when nothing had been burned.
  The chain's counter was backfilled by `migrate_backfill_historical_alpha_burned`.
  As a result, α out − α held − α burned is no longer exactly zero: the remainder is
  emission not yet paid out.
- **Yields.** sn119 gives validators 9.4% of its emission, so its yield is 0.001% a
  day, not 0.29%. Where the slot is the default 41%, the numbers match the old ones.
- **Price drops.** The one-block replay test below shows these are the shares the
  chain pays: big subnets above the gate get more, and small ones get less. With the
  gate switched off, the simulator reproduces the old 1-day drops to a median of
  0.0001 points (1 week: 0.002).
- **`miner_burn`.** It uses the figure the chain itself uses for emission shares.
  The two figures agree on 124 of 128 subnets. At block 9,632,198 they differ on
  sn12, sn43, sn44 and sn93.
- **`root_prop`.** It differs from the old one by a median of 6e-5, and by up to
  0.014 on the re-registered netuids 7, 35 and 47.

### Root selling: an open choice

Since v441, root's dividend α is not sold automatically. It waits in baskets until
holders claim it.

- The price drops and `totals.root_selling` still assume it is sold as it accrues,
  as the old script did. This is the worst case for the price, and it keeps the
  columns' meaning.
- The amount sold is now the chain's real root cut.
- The amount is zero whenever the chain recycles root's share instead (when the sum
  of EMA prices is 1 or less).

To model no root selling, change `root_sells` in `metrics.compute`. Which one to use
is the owners' call.

## Tests

```
pip install '.[test]'
pytest                                            # offline, about 2 s
DTAOSTATS_ONLINE=1 pytest tests/test_online.py    # live one-block replay
python tools/compare_live.py                      # compare with dtaostats.io at its block
```

The offline tests use chain snapshots saved at blocks 9,632,198 and 9,632,199, and
the files dtaostats.io published at block 9,632,198. They check:

- the CSV header, the row set and order, the number formats, and the JSON keys;
- 20 columns against the old output, to float precision;
- each deliberate change: the stale add-on, the burn counter, the validator slot,
  and the dereg candidate (sn40);
- the one-block replay (below);
- the 360-block gate refresh, the halving schedule, the atomic write and the
  simulation invariants.

**One-block replay.** From the state at block B, the test predicts each subnet's τ
emission, chain-buy τ, α injection and α emission in block B+1. It then compares
them with what the chain recorded.

- The τ figures match to within 3 rao (fixed-point truncation).
- The α injection matches to within 50 rao.

## Code

| File                    | What it does                                        |
| ----------------------- | --------------------------------------------------- |
| `dtaostats/chain.py`    | websocket client, storage keys, one batched read    |
| `dtaostats/model.py`    | raw chain integers (fixed point) into floats        |
| `dtaostats/emission.py` | per-block emission, ported from subtensor v497      |
| `dtaostats/simulate.py` | price-drop simulation                               |
| `dtaostats/metrics.py`  | every column, the dereg candidate and the totals    |
| `dtaostats/output.py`   | CSV and JSON text, atomic write                     |
| `dtaostats/__main__.py` | config, loop, logging                               |
| `tools/compare_live.py` | per-column comparison with the live site            |

### Dependencies

- **`async-substrate-interface`** is the only one, and it is pinned. It brings
  `websockets`, `xxhash`, `cyscale` and `aiosqlite`, and it is the library
  `bittensor` itself uses.
- **numpy** is not needed: the simulation is fast enough in plain Python.
- **`pytest`** is needed only for the tests.

## Not done

- **`F`, `underwater`, `gain`, and `gain100` to `gain140000`.** They describe a
  3,000 τ scenario whose formula could not be recovered from the old output, so they
  are left empty rather than filled with guesses.
  - The scenario's inputs that have a closed form are still written: `TH`, `TH0f`,
    `phi`, `stakef`, `adebt`, `X1`, `X2`, `abought` and `w2`.
  - The frontend shows none of these columns.
- **The footer's "increase of locked τ".** Its formula was not confirmed, so
  `totals` leaves it out.
- **Moving emission shares.** The price-drop simulation keeps each subnet's emission
  share fixed for 28 days. On chain, the share moves as the EMA price follows the
  price.
- **The `marker` field.** It is not written. The frontend works the markers out from
  `registered_at`.
