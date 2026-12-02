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

Without Docker (Python 3.10 to 3.14, all tested):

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
| `INTERVAL`   | `12`                                        | seconds between block checks    |
| `DATA_DIR`   | `./data`                                    | host folder compose mounts      |
| `SIM_STEP`   | `20`                                        | blocks per simulation step      |

- For past blocks, use an archive node such as `wss://archive.chain.opentensor.ai:443`.
- Every 12 s (one block) it checks the finalised head, which costs one call. A full
  run happens only when the block has moved, so the files track the chain block by
  block for about 2 to 5 calls per block. Set `INTERVAL=120` for the old cadence.
- Your own lite node is kinder to the public endpoints.

## Logging

One line per run:

```
2026-12-02 08:13:24,913 INFO run block=9632925 subnets=128 read_s=0.45 compute_s=0.70 total_s=1.15 root_sells=true dereg=40 node=wss://entrypoint-finney.opentensor.ai:443
```

The fields are:

- the block read;
- the subnets written;
- the time spent reading and computing;
- whether the chain is paying root dividends (see "Root selling");
- the subnet next in line for deregistration;
- the node, as scheme, host and port only, so a key in a paid node URL never reaches
  the log (the full URL is also masked in error messages and tracebacks).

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

- That is 2 to 5 calls a run, down from 5 to 8 (measured on finney over four runs on
  new blocks, before and after).
- The netuid list (`state_getKeysPaged` twice and a flag read, 3 calls) is kept between
  runs. The batch also reads `TotalNetworks` and each listed netuid's `NetworksAdded`;
  the list is taken again, at the same block, when the count differs from the one seen
  when it was taken, when a listed netuid is gone, or when the runtime changes.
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

New keys. They are additive: a reader of the old format can ignore them. The
`snNN.*` and `totals` fields are the optional ones the Part 1 frontend reads.

| Field                    | Meaning                                                    |
| ------------------------ | ---------------------------------------------------------- |
| `snNN.moving_price`      | `SubnetMovingPrice`, which drives emission and dereg order |
| `snNN.dereg`             | `"now"` for the subnet the chain prunes next, else `""`    |
| `totals.emission`        | τ per block emitted to subnets (0.5 since the halving)     |
| `totals.root_selling`    | τ value per block of root's dividend α, if sold            |
| `totals.burned_as_alpha` | τ value per block of α burned or recycled, gamma included  |
| `block_time`             | chain timestamp of `block`, in seconds                     |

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
cut, min(0.41·RootProp, slot), divided by the staked α. Week, 4-week and year are
7, 28 and 365.25 times the day, as before.

### Price drops

`dtaostats/simulate.py` runs each subnet for 28 days at its current emission, in
steps of 20 blocks. Each step has:

- an injection at the pool price, under the cap;
- a chain buy with the excess τ;
- root's dividend α sold into the pool;
- gamma: a subnet with `SubnetGammaEmission` shares sells that part of its α
  emission (0.35% on sn93, 3% to 10% on sn3, 76, 81, 91, 97 and 120). The τ buys α on the
  target (sn28, 51, 53, 117), which is burned. The chain does this once per epoch;
  here it is spread evenly over the blocks, at the starting prices;
- for `est_yield_per_4week%` only, the miners' unburned α sold as well.

It records the price at 1, 7 and 28 days. A whole run (decode, simulate, write) takes
about 0.7 s in plain Python. A subnet whose miners keep nothing is simulated once, as
both variants are then the same.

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
| `price_drop_*`, `est_yield_*`     | full price share, no gate                | chain shares, gate, cap and chain buy     |
| `miner_burn`, `burnpct`           | owner hotkey's share of `Incentive`      | `MinerBurned`                             |
| `root_prop`                       | worked out with the inflated `alpha_out` | `RootProp` from storage                   |
| `F`, `underwater`, `gain*`        | an undocumented scenario                 | left empty                                |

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
  chain pays: big subnets above the gate get more, and small ones get less. With the
  gate switched off, the simulator reproduces the old 1-day drops to a median of
  0.0001 points (1 week: 0.002).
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

The offline tests use these fixtures:

- chain snapshots saved at blocks 9,632,198 and 9,632,199, and at 9,632,159 and
  9,632,160 (a gate refresh block);
- the files dtaostats.io published at block 9,632,198.

They check:

- the CSV header, the row set and order, the number formats, and the JSON keys;
- 19 columns against the old output to 1e-13 relative, and `tao_dereg_excess` to
  1e-5;
- each deliberate change: the stale add-on, the burn counter, the validator slot,
  and the dereg candidate (sn40);
- the one-block replay (below);
- the gate bar recomputed at block 9,632,160, which must equal what the chain stored;
- gamma flows and the burned total;
- the halving schedule, the paired atomic write and the simulation invariants;
- the simulation against its first plain version (`tests/test_simulate.py`), equal to
  the last bit on the fixtures, at a step that does not divide a day, and across a
  halving;
- the service loop (`tests/test_loop.py`): after a dropped connection it reconnects,
  and it skips a block it has already written; network errors log one line, other
  errors their traceback, and the node URL is logged without its key;
- the kept netuid list (`tests/test_chain.py`, a fake node): not listed again while
  unchanged, listed again for a new subnet, a dissolve plus register at the same
  count, and a runtime upgrade.

**One-block replay.** From the state at block B, the test predicts each subnet's τ
emission, chain-buy τ, α injection and α emission in block B+1. It then compares
them with what the chain recorded.

- The τ figures match to within 3 rao (fixed-point truncation).
- The α injection matches to within 50 rao.
- Ten random blocks between 9,601,938 and 9,630,965 also stayed within 2 rao.

## Code

| File                    | What it does                                        |
| ----------------------- | --------------------------------------------------- |
| `dtaostats/chain.py`    | websocket client, storage keys, one batched read    |
| `dtaostats/model.py`    | raw chain integers (fixed point) into floats        |
| `dtaostats/emission.py` | per-block emission, ported from subtensor v497      |
| `dtaostats/simulate.py` | price-drop simulation                               |
| `dtaostats/metrics.py`  | every column, the dereg candidate and the totals    |
| `dtaostats/output.py`   | CSV and JSON text, paired atomic write              |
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
  - What is known, from all 128 rows at block 9,632,198:
    - `gain` always equals `gain3000`. So `gainN` is the scenario's τ gain with
      N τ in place of `TH`.
    - `gainN` = −N whenever N is 5% of `tao_in` or less.
    - `F` = 1 + `phi` whenever `stakef` is 0.
    - `underwater` is not simply `F` < 1: 8 rows disagree.
  - The frontend shows none of these columns.
- **The footer's "increase of locked τ".** Its formula was not confirmed, so
  `totals` leaves it out.
- **Moving emission shares.** The price-drop simulation keeps each subnet's emission
  share fixed for 28 days. On chain, the share moves as the EMA price follows the
  price.
- **The `marker` field.** It is not written. The frontend works the markers out from
  `registered_at`.
